"""The script scout's questions to Qwen: plan queries, choose results, take notes, check support, find gaps, report."""
import json, re

from pageload import MIN_TEXT
from pagetext import norm
from passages import PAGE_CHARS
from ranking import STOP, source_tier


def per_round_ok(out, k): return sum(1 for kk, _ in out if kk == k) < 4


class StepsMixin:
    """Every step asks one small JSON question and checks the answer; the program carries it out."""
    def plan(self, question):
        b = self.budget; left = {k: b['queries'][k] - self.used[k] for k in ('web', 'onion')}
        kinds = [k for k in ('web', 'onion') if left[k] > 0 and any(e.kind == k for e in self.engines.values())]
        if not kinds: return []
        lim = ', '.join(f'{min(left[k], 4)} "{k}" quer{"y" if min(left[k], 4) == 1 else "ies"}' for k in kinds)
        example = json.dumps({'queries': [{'kind': k, 'q': 'short keyword query'} for k in kinds]})
        prompt = (f'Research question:\n{question}\n\nWrite exactly {lim}. Never copy the full question; use concise search terms '
                  f'and distinct phrasings. For "web" queries you may optionally include "categories" ("news" or "science" only when clearly appropriate), '
                  f'"time_range" ("month" or "year" for recent topics), or "language" (e.g. "fa", "ru", "zh" for country-specific questions). '
                  f'For "onion" queries, Tor engines match plain title keywords, so use 1-3 concrete noun/entity words (no "which"/"how"/"safely").\n'
                  f'Return only: {example}')
        got = self._take_queries(self.ask('plan', prompt, 600).get('queries'), kinds)
        if not got:
            got = self._take_queries(self.ask('plan-retry', prompt + '\nThe "queries" list is required and must not be empty.', 600).get('queries'), kinds)
        if not got:                                         # last resort: keywords from the question, logged
            words = [w for w in re.findall(r'[A-Za-z][A-Za-z0-9-]{3,}', question) if w.lower() not in STOP][:6]
            got = self._take_queries([{'kind': k, 'q': ' '.join(words[:6 if k == 'web' else 2])} for k in kinds], kinds)
            self.event('fallback_queries', queries=got)
        return got

    def _take_queries(self, qs, kinds):
        out = []
        self.query_params = getattr(self, 'query_params', {})
        for q in qs or []:
            if not isinstance(q, dict): continue
            k, text = q.get('kind'), ' '.join(str(q.get('q', '')).split())[:200]
            if k in kinds and text and self.used[k] < self.budget['queries'][k] and per_round_ok(out, k):
                self.used[k] += 1; out.append((k, text))
                ps = {pk: q[pk] for pk in ('categories', 'language', 'pageno', 'time_range') if q.get(pk) not in (None, '')}
                if ps: self.query_params[(k, text)] = ps
        return out

    def choose(self, question, cands, k):
        room = self.budget['pages'] - len(self.pages)
        if room <= 0 or not cands: return []
        shown = cands[:20]
        def tag_str(c):
            parts = [c['kind'], c['engine']]
            tier = source_tier(c['url'], c.get('label', ''))
            if tier not in ('unknown', 'onion'): parts.append(tier)
            if c.get('label'): parts.append(c['label'])
            if c.get('consensus', 1) > 1: parts.append(f'x{c["consensus"]}')
            return ', '.join(parts)
        lines = '\n'.join(f'[{i}] ({tag_str(c)}) {c["title"]} — {c["url"]}\n    {c["snippet"][:240]}'
                          for i, c in enumerate(shown))
        k = min(room, k)
        r = self.ask('choose', f'Research question:\n{question}\n\nSearch results:\n{lines}\n\nPick up to {k} results most likely to '
                               f'contain solid, specific information. Prefer primary/official sources, distinct sites, and results '
                               f'found by multiple engines (x2+). Avoid results marked "warning" or "blog/forum" when stronger sources exist.\n'
                               f'Return {{"read": [result numbers]}}')
        ids = [i for i in r.get('read', []) if isinstance(i, int) and 0 <= i < len(shown)]
        if not ids: ids = list(range(min(k, len(shown))))           # fallback: engine order
        return [shown[i] for i in dict.fromkeys(ids)][:k]

    def add_note(self, claim, quote, page, translation=''):
        q = ' '.join(str(quote).split())
        if len(q) < 12 or norm(q) not in page['norm']:
            self.rejected_quotes += 1; return None
        n = dict(id=len(self.notes) + 1, claim=' '.join(str(claim).split())[:2000], quote=q[:4000], url=page['url'],
                 title=page['title'][:300], page_sha256=page['sha256'], fetched=page['fetched'], kind=page['kind'],
                 label=page['label'], net=self.network, round=self.round, verified=True)
        if page.get('published'): n['published'] = str(page['published'])[:32]
        if page.get('lang'): n['lang'] = str(page['lang'])[:16]
        if page.get('tier'): n['tier'] = str(page['tier'])[:24]
        tr = ' '.join(str(translation or '').split())[:2000]
        if tr: n['translation'] = tr
        self.notes.append(n); return n

    def _summarize_slice(self, task, question, title, url, view, lang=''):
        lang_hint = (' If the quote is NOT in English, keep "quote" verbatim in the original language and add "translation" in English.'
                     if lang and lang != 'en' else '')
        r = self.ask(task, f'Research question:\n{question}\n\nPage: {title}\nURL: {url}\n---\n{view}\n---\n'
                           f'Summarise what this page says that is relevant, and give up to 5 notes. Each note is a short claim '
                           f'plus an EXACT quote copied word for word from the page text above (no paraphrase). '
                           f'IMPORTANT: each claim may ONLY restate facts directly stated in its quote — do not add names, numbers, dates, or conclusions not in the quote.{lang_hint}\n'
                           f'Return {{"relevant": true|false, "summary": "...", "notes": [{{"claim": "...", "quote": "...", "translation": ""}}]}}', 2000)
        cand_notes = []
        for n in (r.get('notes') or [])[:5]:
            if not isinstance(n, dict): continue
            claim, quote = ' '.join(str(n.get('claim', '')).split()), ' '.join(str(n.get('quote', '')).split())
            tr = ' '.join(str(n.get('translation', '')).split())
            if len(quote) < 12 or norm(quote) not in self.pages[url]['norm']: self.rejected_quotes += 1
            elif claim: cand_notes.append((claim, quote, tr))
        return str(r.get('summary', '')), cand_notes

    def read(self, question, cand):
        got = self.load(cand)
        if not got: return False
        page, text, _ = got; url, title = page['url'], page['title']
        if len(text) > PAGE_CHARS:
            view = self.top_passages(question, url=url, max_chars=PAGE_CHARS)
            self.event('passages_selected', url=url[:200], chars=len(view), total=len(text))
        else:
            view = text
        s1, cand_notes = self._summarize_slice('summarize', question, title, url, view, page.get('lang', ''))
        summaries = [' '.join(s1.split())] if s1.strip() else []
        # For very long pages, summarize a second slice from chunks not already shown in slice 1.
        if self.job.get('long_page_chunks', True) and len(text) > int(PAGE_CHARS * 1.5):
            all_chunks = self.page_chunks.get(url, [])
            unseen = [c for c in all_chunks[len(all_chunks) // 2:] if c[:120] not in view]
            tail_view = '\n[...]\n'.join(unseen)[:PAGE_CHARS]
            if len(tail_view) >= MIN_TEXT:
                s2, more = self._summarize_slice('summarize-part2', question, title, url, tail_view, page.get('lang', ''))
                if s2.strip(): summaries.append(' '.join(s2.split()))
                seen_q = {norm(c[1]) for c in cand_notes}
                cand_notes += [m for m in more if norm(m[1]) not in seen_q][:3]
        page['summary'] = ' '.join(summaries)[:2000]
        ok = self.support([(c, q) for c, q, _ in cand_notes]) if cand_notes else set()
        for i, (claim, quote, tr) in enumerate(cand_notes):
            if ok is None or i in ok: self.add_note(claim, quote, page, translation=tr)
            else: self.unsupported += 1
        return True

    def support(self, cand_notes):
        """Second opinion: does each (verbatim) quote by itself state its claim? Returns the indices kept, or None to keep all."""
        lines = '\n'.join(f'[{i}] CLAIM: {c}\n    QUOTE: {q}' for i, (c, q) in enumerate(cand_notes))
        r = self.ask('support', f'Check each claim against its quote.\n{lines}\n\nA claim is supported only if the quote by itself '
                                f'states it. Mark it unsupported if the claim adds names, numbers, dates, places or conclusions '
                                f'that are not in the quote, or if the quote is in another language and does not say the same thing.\n'
                                f'Return {{"supported": [claim numbers], "unsupported": [claim numbers]}}', 400)
        sup = r.get('supported')
        if not isinstance(sup, list): self.event('support_check_failed'); return None
        return {i for i in sup if isinstance(i, int) and not isinstance(i, bool)}

    def gaps(self, question):
        notes = '\n'.join(f'[n{n["id"]}] {n["claim"]}' for n in self.notes[-60:]) or '(none yet)'
        left = {k: self.budget['queries'][k] - self.used[k] for k in ('web', 'onion')}
        kinds = [k for k in ('web', 'onion') if left[k] > 0 and any(e.kind == k for e in self.engines.values())]
        if not kinds: return []
        r = self.ask('gaps', f'Research question:\n{question}\n\nNotes so far:\n{notes}\n\nWhat is still missing or contradictory? '
                             f'If the question is answered well, set done. Otherwise write new queries (kinds: {", ".join(kinds)}).\n'
                             f'Return {{"done": true|false, "gaps": ["..."], "queries": [{{"kind": "...", "q": "..."}}]}}')
        if r.get('done') is True: return []
        return self._take_queries(r.get('queries'), kinds)

    def report(self, question):
        if not self.notes: return '# Report\n\nNo verified notes were collected.\n'
        notes = '\n'.join(f'[n{n["id"]}] ({n["kind"]}{", " + n["label"] if n["label"] else ""}) {n["claim"]} — {n["url"]}' for n in self.notes)
        r = self.ask('report', f'Research question:\n{question}\n\nVerified notes:\n{notes}\n\nWrite a concise report in Markdown that '
                               f'answers the question using ONLY these notes. Cite every sentence with note ids like [n3]. Say clearly what '
                               f'is uncertain or missing.\nReturn {{"report": "markdown text"}}', 3000)
        text = str(r.get('report', '')).strip() or 'The model did not produce a report.'
        valid = {f'n{n["id"]}' for n in self.notes}
        text = re.sub(r'\[(n\d+)\]', lambda m: m.group(0) if m.group(1) in valid else '[unverified]', text)
        return f'# {question}\n\n{text}\n'
