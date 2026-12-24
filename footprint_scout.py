"""Footprint scout: is ONE email, username or phone number mentioned on onion pages? The dark part of a self-audit.

Every query is the token alone. No model takes part: the engines' own results are opened, nothing else, and code copies
the text around an exact mention. Secrets and other people are taken out (footprint.py) before anything is written."""
import json
from urllib.parse import urlsplit

import footprint as F
from pagetext import clean_text, norm
from ranking import rank
from scout import Scout
from webfetch import PREFETCH, BudgetSpent


class FootprintScout(Scout):
    # No model reads the pages, so more of them fit in: about 12 minutes, 15 with the last slow page.
    PROFILES = {'footprint': dict(rounds=1, queries={'web': 0, 'onion': 1}, pages=20, mbytes=50, minutes=12)}
    min_text = 1                            # a paste of one line is a finding too

    def __init__(self, job, out, **kw):
        token = job.get('footprint')
        if not F.token_kind(token): raise ValueError('footprint: not one email address, username or phone number')
        if job.get('network') != 'tor' or job.get('driver', 'script') != 'script' or job.get('question') is not None:
            raise ValueError('footprint: only over Tor, without a question, with the script driver')
        self.token = token; self.mention = F.mention(token); self.passages = {}
        # No Wayback Machine: it would be told the address of a page about this person.
        job = dict(job, question=token, profile='footprint', wayback_fallback=False)
        super().__init__(job, out, **dict(kw, chat=self._no_model, extras=False))
        self.engines = {n: e for n, e in self.engines.items() if e.kind == 'onion' and not e.cfg['static']}

    def _no_model(self, *a, **k): raise RuntimeError('a footprint run never asks the model')
    def ask(self, *a, **k): self._no_model()

    def _ask_engine(self, e, query, params=None):
        """The last step before a query leaves the VM: it is the token and nothing else, or it is not sent."""
        if params or query != self.job['footprint'] or not F.token_kind(query): raise ValueError('only the token may be sent')
        return super()._ask_engine(e, query)

    def event(self, kind, **kw):
        """Events are exported: addresses without other people's data, errors only by name (their text comes from the site)."""
        for k in ('url', 'to', 'onion', 'same_as'):
            if k in kw: kw[k] = F.safe_url(kw[k], self.token)
        if 'why' in kw: kw['why'] = str(kw['why']).split(':')[0][:60]
        super().event(kind, **kw)

    def search(self, kind, query, params=None):
        n = len(self.searches)
        found = super().search(kind, query, params)
        for s in self.searches[n:]:         # exported: of a result that does not mention the token only its address
            if s['error']: s['error'] = s['error'].split(':')[0]
            s['results'] = [dict(r, url=F.safe_url(r['url'], self.token), title=self._title(r['title']),
                                 snippet=' '.join(F.excerpts(r['snippet'], self.token, 1))) for r in s['results']]
        return found

    def _title(self, t): return F.title(t, self.token) if self.mention.search(F.prepare(t)) else ''

    def _says(self, c): return bool(self.mention.search(F.prepare(c['title'] + '\n' + c['snippet'])))

    def _may_open(self, url): return (urlsplit(url).hostname or '').endswith('.onion') and F.url_ok(url, self.token)

    def _fetch_page(self, cand):
        raw, url, date = super()._fetch_page(cand)
        return (None if raw is None else F.columns(raw)), url, date

    def _page_simhash(self, url, text): return 0          # pages of one dump look alike; none may be skipped for that

    def _find_onion_location(self, cand, url, title, doc): return None

    def read(self, question, cand):
        got = self.load(cand)
        if not got: return False
        page, text, doc = got
        if not self._may_open(page['url']):               # redirected to the clear web or to an address with someone's data
            del self.pages[page['url']]; self.outcome[cand['url']] = 'skipped'; return False
        head = doc.find('title') if doc else None         # not the engine's title: a quote must stand on the page
        head = clean_text(head.text()) if head else ''
        quotes = F.excerpts(head + '\n' + text, self.token)
        self.passages[page['url']] = quotes
        page.update(title=F.title(head, self.token) if quotes else '', norm=norm('\n[...]\n'.join(quotes)))
        for q in quotes: self.add_note(f'{self.token} is mentioned on this page', q, page)
        return True

    def run(self):
        self.round = 1; status = 'complete'; cands = []
        try:
            if self.job.get('log_exit_ip'): self.record_exit_ip()
            if self.budget['queries']['onion'] > 0:
                self.used['onion'] = 1
                cands = [c for c in self.search('onion', self.token) if self._may_open(c['url'])]
            cands = sorted(rank(self.token, cands), key=lambda c: not self._says(c))       # results that show the token first
            for i, c in enumerate(cands):
                if len(self.pages) >= self.budget['pages']: break
                if c['url'] in self.pages or urlsplit(c['url']).hostname in self.blocked_hosts: continue
                self.prefetch([x['url'] for x in cands[i:i + PREFETCH]])
                self.read(self.token, c)
        except BudgetSpent as b:
            status = f'stopped: {b}'
        # An engine shows the token but its page was not read: listed as "not read", never as a finding.
        for c in cands:
            why = self.outcome.get(c['url'], 'not opened')
            if why in ('not opened', 'could not be loaded') and self._says(c) and len(self.unread) < 10:
                self.unread.append(dict(title=self._title(c['title'])[:200], url=c['url'][:300], kind='onion', why=why))
        self.write(self.report(self.token), status)
        return status

    def report(self, question):
        if not self.notes: return '# Report\n\nNo page that was read has an exact mention.\n'
        cites = ' '.join(f'[n{n["id"]}]' for n in self.notes)
        return f'# {self.token}\n\n{self.token} is mentioned on these pages: {cites}\n'

    def _snapshots(self):
        """Not whole pages: only the passages, as they stand in the notes."""
        return [json.dumps(dict(page_sha256=p['sha256'], url=u, text='\n[...]\n'.join(self.passages[u])), ensure_ascii=False) + '\n'
                for u, p in self.pages.items() if self.passages.get(u)]
