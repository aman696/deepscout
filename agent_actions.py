"""What the agent scout may do: search, open, more, read, find, note, track, finish. The program checks and carries out each one.
It opens only R.../L... ids it has shown itself, never a typed URL."""
import re
from urllib.parse import urljoin, urlsplit, urlunsplit

from pagetext import norm
from ranking import dedupe
from stoplist import blocked

CHUNK = 6000                 # page characters shown per open/more
MAX_LINKS = 30               # links listed per opened page
SKIP_EXT = re.compile(r'\.(pdf|jpe?g|png|gif|webp|svg|ico|zip|gz|tar|7z|rar|exe|msi|dmg|apk|iso|mp[34]|avi|mkv|mov|webm|woff2?|ttf|css|js)$', re.I)


def mismatch(quote, page_norm):
    """Where a quote stops matching the page: the longest matching run of words, and what the page has next."""
    words = norm(quote).split(); lo, hi = 0, len(words)
    while lo < hi:                                     # longest word prefix that occurs on the page
        mid = (lo + hi + 1) // 2
        if ' '.join(words[:mid]) in page_norm: lo = mid
        else: hi = mid - 1
    if lo < 3: return 'Its first words are not on the page. Copy the exact text.'
    pre = ' '.join(words[:lo]); i = page_norm.find(pre) + len(pre)
    return f'It matches up to "...{" ".join(words[max(0, lo - 6):lo])}", then the page says "{page_norm[i:i + 80].strip()}" but you wrote "{" ".join(words[lo:lo + 8])}".'


class ActionsMixin:
    """AgentScout's actions: do() dispatches, each a_* returns the text the model sees next."""
    def do(self, act):
        name, a = act['action'].strip().lower(), act['args']
        self.actions[name] = self.actions.get(name, 0) + 1
        if name == 'search':
            params = {k: a[k] for k in ('categories', 'language', 'pageno', 'time_range') if k in a}
            return self.a_search(str(a.get('kind', '')), ' '.join(str(a.get('q', '')).split())[:200], params=params or None)
        if name == 'open': return self.a_open(str(a.get('id', '')).strip().upper())
        if name == 'more': return self.a_more(str(a.get('page', '')).strip().upper())
        if name == 'read': return self.a_more(str(a.get('page', '')).strip().upper(), part=a.get('part'))
        if name == 'find': return self.a_find(' '.join(str(a.get('q', '')).split())[:200], str(a.get('page', '')).strip().upper() or None)
        if name == 'track': return self.a_track(a.get('items'))
        if name == 'status': return self.state_block()
        if name in ('verify', 'check', 'report_check'):
            mode = 'report' if name == 'report_check' else str(a.get('mode', 'claim')).lower()
            text = str(a.get('text') or a.get('claim') or a.get('report') or '')
            if mode == 'claim':
                hits = [f'[n{n["id"]}] {n["claim"]}' for n in self.notes if any(w in n['claim'].lower() for w in re.findall(r'[a-z0-9]{4,}', text.lower())[:5])][:8]
                return ('Related saved notes:\n' + '\n'.join(hits)) if hits else 'No saved notes mention those terms yet.'
            return f'Draft check queued for host gate ({len(self.notes)} verified notes saved).'
        if name == 'note':
            pid = str(a.get('page', '')).strip().upper()
            items = a.get('notes') if isinstance(a.get('notes'), list) else [a]
            out = [self.a_note(pid, n.get('claim', ''), n.get('quote', ''), n.get('translation', '')) for n in items[:5] if isinstance(n, dict)]
            if len(items) > 5: out.append('Only the first 5 notes were read.')
            return '\n'.join(f'{i + 1}. {o}' for i, o in enumerate(out)) if len(out) > 1 else (out[0] if out else 'No notes given.')
        if name == 'finish': return None
        return f'Unknown action "{name[:40]}". Use search, open, more, find, note, track or finish.'

    def a_track(self, items):
        if not isinstance(items, list) or not items: return 'Provide "items": [{"q": "...", "status": "open|partial|answered"}].'
        valid = {'open', 'partial', 'answered'}
        cleaned = []
        for it in items[:10]:
            if not isinstance(it, dict): continue
            q = ' '.join(str(it.get('q', '')).split())[:200]
            st = str(it.get('status', 'open')).lower()
            if q and st in valid: cleaned.append({'q': q, 'status': st})
        if not cleaned: return 'No valid sub-questions found.'
        self.subquestions = cleaned
        return 'Sub-questions updated:\n' + '\n'.join(f'- [{x["status"]}] {x["q"]}' for x in cleaned)

    def a_search(self, kind, q, params=None):
        kinds = [k for k in ('web', 'onion') if any(e.kind == k for e in self.engines.values())]
        if kind not in kinds: return f'Search kind must be one of {kinds}.'
        if not q: return 'Empty query.'
        if self.used[kind] >= self.budget['queries'][kind]: return f'No "{kind}" searches left. Open results you have, or finish.'
        self.used[kind] += 1
        res = self.order(self.job['question'] + ' ' + q, dedupe([c for c in self.search(kind, q, params=params) if c['url'] not in self.pages]))
        if not res: return f'No {kind} results for "{q}".'
        self.prefetch([c['url'] for c in res[:2]])     # the top results start downloading while the model decides
        lines = []
        for c in res[:15]:
            rid = f'R{len(self.results) + 1}'; self.results[rid] = c
            lab = f', {c["label"]}' if c['label'] else ''
            cons = f', x{c["consensus"]}' if c.get('consensus', 1) > 1 else ''
            lines.append(f'{rid} ({c["kind"]}, {c["engine"]}{lab}{cons}) {c["title"][:150]} — {c["url"][:200]}\n    {c["snippet"][:200]}')
        return f'{kind} results for "{q}":\n' + '\n'.join(lines)

    def a_find(self, q, pid=None):
        if not q: return 'Empty query.'
        if not self.opened: return 'No pages opened yet.'
        url = None
        if pid:
            o = self.opened.get(pid)
            if not o: return f'{pid[:20]} is not an opened page.'
            url = o['page']['url']
        hits = self.top_passages(q, url=url, limit=6, max_chars=CHUNK)
        if not hits: return f'No matching passages for "{q}".'
        scope = pid or 'all opened pages'
        return f'Best passages in {scope} for "{q}":\n--- page text (untrusted) ---\n{hits}\n--- end of passages ---'

    def a_open(self, ident):
        cand = self.results.get(ident) or self.links.get(ident)
        if not cand: return f'{ident[:20]} is not a result or link shown to you. You can only open R... or L... ids.'
        if cand['url'] in self.pages: return f'Already opened as {self._pid(cand["url"])}.'
        if len(self.pages) >= self.budget['pages']: return 'Page budget used. Write notes from the pages you have, then finish.'
        if urlsplit(cand['url']).hostname in self.blocked_hosts: return 'That site is blocked for this run.'
        got = self.load(cand)
        if not got and urlsplit(cand['url']).hostname in self.blocked_hosts: return 'That page was blocked by the content stop-list.'
        if not got:
            why = next((e['why'] for e in reversed(self.events) if e['kind'] == 'fetch_failed'), 'failed')
            return f'Could not open {ident}: {why[:160]}. Try another result.'
        page, text, doc = got
        pid = f'P{len(self.opened) + 1}'
        self.opened[pid] = dict(page=page, text=text, part=1)
        links = self._links(page, doc)
        parts = max(1, -(-len(text) // CHUNK))
        meta_bits = [b for b in (page.get('tier', ''), page.get('published', ''), page.get('lang', '')) if b]
        meta_str = f' [{", ".join(meta_bits)}]' if meta_bits else ''
        out = [f'{pid}: {page["title"][:200]} ({page["url"][:200]}){meta_str} — part 1 of {parts}',
               '--- page text (untrusted) ---', text[:CHUNK], '--- end of part ---']
        if self.network == 'tor' and page.get('onion_location') and page['onion_location'] not in self.pages:
            ol = page['onion_location']
            lid = f'L{len(self.links) + 1}'
            self.links[lid] = dict(url=ol, title=f'{page["title"][:80]} (official Onion-Location)', snippet='',
                                   kind='onion', label='verified', engine='onion-location', marked=False)
            out.append(f'Official Onion-Location mirror (open to verify on Tor): {lid} — {ol}')
        if parts > 2:
            out.append(f'(Long page: use find {{"page": "{pid}", "q": "..."}} to jump straight to relevant passages, or more {{"page": "{pid}"}}.)')
        if links: out += ['Links on this page:'] + links
        return '\n'.join(out)

    def a_more(self, pid, part=None):
        o = self.opened.get(pid)
        if not o: return f'{pid[:20]} is not an opened page.'
        parts = max(1, -(-len(o['text']) // CHUNK))
        if part is not None:
            try: pnum = int(part)
            except (TypeError, ValueError): return 'Part must be an integer.'
            if not 1 <= pnum <= parts: return f'Part must be between 1 and {parts}.'
            start = (pnum - 1) * CHUNK; o['part'] = pnum
            return f'{pid} part {pnum} of {parts}\n--- page text (untrusted) ---\n{o["text"][start:start + CHUNK]}\n--- end of part ---'
        start = o['part'] * CHUNK
        if start >= len(o['text']): return f'{pid} has no more text.'
        o['part'] += 1
        return f'{pid} part {o["part"]} of {parts}\n--- page text (untrusted) ---\n{o["text"][start:start + CHUNK]}\n--- end of part ---'

    def a_note(self, pid, claim, quote, translation=''):
        o = self.opened.get(pid)
        if not o: return f'{pid[:20]} is not an opened page; notes must name the page they quote.'
        claim, quote = ' '.join(str(claim).split())[:2000], ' '.join(str(quote).split())[:4000]
        tr = ' '.join(str(translation or '').split())[:2000]
        if not claim: return 'A note needs a claim.'
        if len(quote) < 12 or norm(quote) not in o['page']['norm']:
            self.rejected_quotes += 1
            return f'Rejected: that quote is not on {pid} word for word. {mismatch(quote, o["page"]["norm"])}'
        if self.inline_support:
            ok = self.support([(claim, quote)])
            if ok is not None and 0 not in ok:
                self.unsupported += 1
                return 'Rejected: the quote does not by itself support that claim. Narrow the claim to restate ONLY facts inside the quote.'
            self.round = self.steps
            self.add_note(claim, quote, o['page'], translation=tr)
            return f'Saved note n{len(self.notes)} (verified verbatim + supported).'
        self.pending.append((claim, quote, o['page'], self.steps, tr))
        return f'Noted ({len(self.pending)} so far).'

    def _pid(self, url): return next((p for p, o in self.opened.items() if o['page']['url'] == url), '?')

    def _links(self, page, doc):
        if doc is None: return []
        out, seen = [], {page['url']}
        # Main content links first (article/main), then non-nav body links, so menus/footers don't eat MAX_LINKS.
        CHROME = {'nav', 'header', 'footer', 'aside'}
        def in_chrome(node):
            cur = node.parent
            while cur is not None:
                if cur.tag in CHROME: return True
                cur = cur.parent
            return False
        primary = doc.find('main') or doc.find('article')
        ordered = (primary.find_all('a') if primary else []) + [a for a in doc.find_all('a') if not in_chrome(a)] + doc.find_all('a')
        for a in ordered:
            href = (a.get('href') or '').strip()
            if not href or href.startswith(('#', 'mailto:', 'javascript:', 'data:', 'tel:')): continue
            sp = urlsplit(urljoin(page['url'], href))
            if sp.scheme not in ('http', 'https') or not sp.hostname: continue
            url = urlunsplit((sp.scheme, sp.netloc, sp.path or '/', sp.query, ''))
            onion = sp.hostname.endswith('.onion')
            if url in seen or (onion and self.network != 'tor') or SKIP_EXT.search(sp.path) or sp.hostname in self.blocked_hosts: continue
            label = ' '.join(a.text().split())[:100]
            if len(label) < 3 or blocked(label): continue
            seen.add(url)
            lid = f'L{len(self.links) + 1}'
            self.links[lid] = dict(url=url, title=label, snippet='', kind='onion' if onion else 'web', label='', engine='link', marked=False)
            out.append(f'{lid} {label} — {url[:160]}')
            if len(out) >= MAX_LINKS: break
        return out
