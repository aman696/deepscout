"""Scout: the research agent with no execution power. Runs inside a throwaway cachy VM (network = "internet" or "tor").

The PROGRAM drives every step; Qwen (through cachy's relay, plain chat, no tools) only answers small JSON questions:
which queries to run, which results to read, what a page says (with exact quotes), what is still missing, and the
final report. Nothing Qwen writes is ever executed. The only actions are the program's own:
  search(kind, query)  -> engine plug-ins (search/engines/*) of that kind usable on this network
  fetch(url)           -> GET through the guest proxy, text types only, size caps, no JavaScript, no cookies
  note(claim, quote)   -> kept only if the quote occurs verbatim in the fetched page text
Outputs in OUT (exported by the host, then checked by gate.py): dossier.jsonl, searches.jsonl, pages.jsonl, report.md, run.json

Usage (in the guest): python3 scout.py JOB.json OUTDIR
"""
import http.cookiejar, json, sqlite3, sys, threading, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import engines as E          # noqa: E402
import extras as X           # noqa: E402
from engine_search import SearchMixin        # noqa: E402
from model_chat import ChatMixin, all_json, first_json       # noqa: E402, F401  (re-exported: agent scout and tests use S.*)
from pageload import LoadMixin               # noqa: E402
from pagetext import clean_text, detect_lang, extract_page_date, hamming, norm, parse_onion_location, simhash64     # noqa: E402, F401
from passages import PAGE_CHARS, PassageMixin                # noqa: E402, F401
from ranking import SHORT_ONION, canon_url, dedupe, on_topic, rank                  # noqa: E402, F401
from scout_output import OutputMixin         # noqa: E402
from scout_steps import StepsMixin           # noqa: E402
from stoplist import LEGAL_TERM, blocked, load_blocklist     # noqa: E402, F401  (not BLOCKLIST: a copy here would not see a patch)
from webfetch import PREFETCH, BudgetSpent, FetchMixin, NoDowngrade                 # noqa: E402, F401

PROFILES = {
    'plain': dict(rounds=1, queries={'web': 1, 'onion': 0}, pages=2, mbytes=20, minutes=15),
    'short': dict(rounds=1, queries={'web': 1, 'onion': 1}, pages=4, mbytes=50, minutes=25),
    'deep':  dict(rounds=4, queries={'web': 12, 'onion': 8}, pages=60, mbytes=200, minutes=45),
}
FALLBACKS = 3               # extra results tried per kind and round when pages fail


class Scout(FetchMixin, SearchMixin, LoadMixin, PassageMixin, ChatMixin, StepsMixin, OutputMixin):
    """One run: budget, state and the loop. Each mixin is one side of the work, in its own file."""
    PROFILES = PROFILES

    def __init__(self, job, out, chat=None, fetcher=None, engines=None, clock=time.monotonic, extras=None):
        self.job, self.out, self.clock = job, Path(out), clock
        self.out.mkdir(parents=True, exist_ok=True)
        p = dict(self.PROFILES[job.get('profile', 'short')]); p.update(job.get('budget', {}))
        self.budget = p
        self.network = job.get('network', 'tor')
        self.chat = chat or self._relay_chat
        self.fetch_raw = fetcher or self._http_get
        if engines is None:
            engines, errs = E.load(HERE / 'engines'); self.engine_errors = errs
        else: self.engine_errors = {}
        allow = set(job.get('engines') or engines)
        self.engines = {n: e for n, e in engines.items() if n in allow and e.usable(self.network)}
        # No cookies, except for engines that opt in (session_cookies = true) and only on their own host, for this run only.
        hosts = sorted({urlsplit(e.cfg['search_url'].replace('{q}', 'x')).hostname for e in self.engines.values() if e.cfg.get('session_cookies')})
        self.cookies = http.cookiejar.CookieJar(http.cookiejar.DefaultCookiePolicy(allowed_domains=hosts or ['cookies.invalid']))
        self.lock = threading.Lock()                 # engines are searched, and pages fetched ahead, in parallel threads
        self._local = threading.local()              # per-thread last_final / onion_location (no races across parallel threads)
        self._ssl_ctx = None                         # cached TLS context (don't reload CA bundle on every fetch)
        self.pool = ThreadPoolExecutor(max_workers=PREFETCH, thread_name_prefix='page'); self.inflight = {}
        self.timing = {'model_s': 0.0, 'net_wait_s': 0.0}   # where the run's time goes: Qwen vs waiting for Tor/WARP
        self.extras = extras if extras is not None else X.Extras(HERE / 'deps')
        self.cleaned = 0; self.dead_engines = set(); self.engine_health = {}; self.seen_simhashes = {}; self.mirrors_skipped = 0
        self.wayback_used = 0; self.archived_pages = 0; self.exit_ip = ''; self._onion_locs = {}
        self.outcome = {}; self.unread = []                   # what became of each result; matching ones never read
        self.t0 = clock(); self.bytes = 0; self.tokens = {'prompt': 0, 'completion': 0}; self.calls = 0
        self.used = {'web': 0, 'onion': 0}; self.pages = {}; self.notes = []; self.searches = []; self.round = 0
        self.blocked_hosts = set(); self.events = []; self.rejected_quotes = 0; self.unsupported = 0; self.blocked_counts = {}
        self.db = sqlite3.connect(':memory:')        # local page & passage index (FTS5 when available); vanishes with the VM
        self.page_chunks = {}                        # fallback / ordered chunk storage per URL
        try:
            self.db.execute('CREATE VIRTUAL TABLE pages USING fts5(url, title, body)')
            self.db.execute('CREATE VIRTUAL TABLE chunks USING fts5(url UNINDEXED, idx UNINDEXED, body)')
            self.fts = True
        except sqlite3.OperationalError:
            self.db.execute('CREATE TABLE pages (url, title, body)')
            self.db.execute('CREATE TABLE chunks (url, idx, body)')
            self.fts = False
        self.transcript = open(self.out / 'transcript.jsonl', 'w')

    def check_time(self):
        if self.clock() - self.t0 > self.budget['minutes'] * 60: raise BudgetSpent('time budget')

    def event(self, kind, **kw):
        self.events.append(dict(t=round(self.clock() - self.t0, 1), kind=kind, **kw))

    def run(self):
        q = self.job['question']; status = 'complete'
        self.round = 1
        try:
            if self.job.get('log_exit_ip'): self.record_exit_ip()
            if self.job.get('health_check'): self.check_engines()
            queries = self.plan(q)
            while queries:
                cands = []
                for kind, text in queries:
                    ps = getattr(self, 'query_params', {}).pop((kind, text), None)
                    cands += [c for c in self.search(kind, text, params=ps) if c['url'] not in self.pages]
                # Include officially advertised Onion-Location mirrors discovered on clear-web pages.
                for od in getattr(self, 'discovered_onions', []):
                    if od['url'] not in self.pages: cands.append(od)
                cands = self.order(q, dedupe(cands))
                kinds = [k for k in ('web', 'onion') if any(c['kind'] == k for c in cands)]
                round_budget = min(self.budget['pages'] - len(self.pages), self.budget['pages'] // max(1, self.budget['rounds']))
                share = max(1, round_budget // max(1, len(kinds)))
                remaining = round_budget
                tried_urls = set()
                queues = {}
                for k in kinds:                     # pass 1: each kind gets its fair share (web first, then onion)
                    kc = [c for c in cands if c['kind'] == k]
                    want = min(share, remaining, self.budget['pages'] - len(self.pages))
                    if want <= 0: continue
                    picks = self.choose(q, kc, want)
                    raw_q = picks + [c for c in kc if c not in picks]
                    # Domain diversity: prefer one page per hostname in pass 1; duplicates stay queued for pass 2 backfill.
                    seen_h, first_h, dup_h = set(), [], []
                    for c in raw_q:
                        h = (urlsplit(c['url']).hostname or '').lower()
                        if h in seen_h: dup_h.append(c)
                        else: seen_h.add(h); first_h.append(c)
                    queue = first_h + dup_h
                    queues[k] = queue
                    got = tries = 0
                    for i, c in enumerate(queue):
                        if got >= want or tries >= want + FALLBACKS or len(self.pages) >= self.budget['pages']: break
                        if c['url'] in self.pages or c['url'] in tried_urls or urlsplit(c['url']).hostname in self.blocked_hosts: continue
                        ahead = [x['url'] for x in queue[i:] if x['url'] not in self.pages and x['url'] not in tried_urls][:min(PREFETCH, want - got + 1)]
                        self.prefetch(ahead)                              # this page and the next ones download in parallel
                        tried_urls.add(c['url']); tries += 1
                        if self.read(q, c): got += 1
                    remaining -= got
                # pass 2: if a kind ran dry (e.g. dead onion sites), roll unused slots to kinds that still have unread candidates
                if remaining > 0 and len(self.pages) < self.budget['pages']:
                    backfill_got = 0
                    for k in kinds:
                        extra_cands = [c for c in queues.get(k, []) if c['url'] not in self.pages and c['url'] not in tried_urls and urlsplit(c['url']).hostname not in self.blocked_hosts]
                        if not extra_cands: continue
                        tries = 0
                        for i, c in enumerate(extra_cands):
                            if remaining <= 0 or tries >= remaining + FALLBACKS or len(self.pages) >= self.budget['pages']: break
                            ahead = [x['url'] for x in extra_cands[i:] if x['url'] not in self.pages][:min(PREFETCH, remaining + 1)]
                            self.prefetch(ahead)
                            tried_urls.add(c['url']); tries += 1
                            if self.read(q, c): remaining -= 1; backfill_got += 1
                    if backfill_got: self.event('budget_rolled_over', filled=backfill_got, remaining=remaining)
                if self.round >= self.budget['rounds']: break
                self.round += 1
                queries = self.gaps(q)
        except BudgetSpent as b:
            status = f'stopped: {b}'
        try: rep = self.report(q)
        except BudgetSpent: rep = f'# {q}\n\nTime budget ran out before the report.\n'
        self.write(rep, status)
        return status


if __name__ == '__main__':
    job = json.loads(Path(sys.argv[1]).read_text())
    drv = job.get('driver', 'script')
    if 'footprint' in job:
        import footprint_scout
        status = footprint_scout.FootprintScout(job, sys.argv[2]).run()
    elif drv == 'agent':
        import agent_scout
        status = agent_scout.AgentScout(job, sys.argv[2]).run()
    elif drv == 'hybrid':
        import agent_scout
        status = agent_scout.HybridScout(job, sys.argv[2]).run()
    else:
        status = Scout(job, sys.argv[2]).run()
    print('SCOUT', status)
