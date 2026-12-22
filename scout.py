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
import hashlib, http.cookiejar, json, os, re, sqlite3, ssl, sys, threading, time, tomllib, urllib.error, urllib.request, zlib
from concurrent.futures import ThreadPoolExecutor
from itertools import zip_longest
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import engines as E          # noqa: E402
import minidom               # noqa: E402
import extras as X           # noqa: E402

MODEL = os.environ.get('SCOUT_MODEL', 'qwen4-35b-a3b-ud-iq3_xxs')
RELAY = os.environ.get('SCOUT_RELAY', 'http://127.0.0.1:8095/v1/chat/completions')
UA = 'Mozilla/5.0 (Windows NT 10.0; rv:140.0) Gecko/20100101 Firefox/140.0'     # Tor Browser's generic ESR UA family
TEXT_TYPES = ('text/html', 'application/xhtml+xml', 'text/plain', 'application/json')
PROFILES = {
    'plain': dict(rounds=1, queries={'web': 1, 'onion': 0}, pages=2, mbytes=20, minutes=15),
    'short': dict(rounds=1, queries={'web': 1, 'onion': 1}, pages=4, mbytes=50, minutes=25),
    'deep':  dict(rounds=4, queries={'web': 12, 'onion': 8}, pages=60, mbytes=200, minutes=45),
}
CA_FILES = ('/etc/ssl/certs/ca-certificates.crt', '/etc/ca-certificates/extracted/tls-ca-bundle.pem', '/etc/ssl/cert.pem')
FALLBACKS = 3               # extra results tried per kind and round when pages fail
MIN_TEXT = 200              # a page with less readable text than this counts as a failed fetch
PAGE_CHARS = 12000           # page text shown to Qwen per summary call
PREFETCH = 3                 # pages downloaded ahead (in parallel) while Qwen reads the current one
PAGE_CAP = 2 * 2**20         # bytes downloaded per page
WAYBACK_CAP = 5              # max Wayback CDX archive fallback lookups per run (~60 req/min global limit)
DOSSIER_VERSION = 2
# Task-specific LLM execution profiles: (temperature, default reasoning_effort).
# Deterministic extraction/verification stays off + low temp; planning/gaps/synthesis can opt into thinking via job['thinking_effort'].
LLM_PROFILES = {
    'summarize': (0.1, 'off'), 'summarize-part2': (0.1, 'off'), 'support': (0.0, 'off'),
    'choose': (0.1, 'off'), 'verify': (0.0, 'off'), 'route': (0.0, 'off'),
    'plan': (0.2, 'off'), 'plan-retry': (0.2, 'off'), 'gaps': (0.2, 'off'),
    'report': (0.2, 'off'), 'agent': (0.2, 'off'),
}
THINKING_TASKS = {'plan', 'gaps', 'report'}


def detect_lang(text):
    """Lightweight script/stopword fallback when trafilatura doesn't supply language metadata."""
    sample = (text or '')[:4000]
    if not sample.strip(): return ''
    if len(re.findall(r'[\u0600-\u06FF]', sample)) >= 40:
        return 'fa' if re.search(r'[\u067E\u0686\u0698\u06AF\u06CC\u06A9]', sample) else 'ar'
    if len(re.findall(r'[\u0400-\u04FF]', sample)) >= 40: return 'ru'
    if len(re.findall(r'[\u4E00-\u9FFF]', sample)) >= 25: return 'zh'
    words = re.findall(r'[a-z]{2,}', sample.lower())
    if len(words) >= 20:
        s = set(words)
        if len(s & {'the', 'and', 'that', 'with', 'for', 'this', 'from'}) >= 3: return 'en'
        if len(s & {'der', 'die', 'das', 'und', 'ist', 'nicht', 'für'}) >= 3: return 'de'
        if len(s & {'les', 'des', 'est', 'une', 'pour', 'dans', 'avec'}) >= 3: return 'fr'
        if len(s & {'los', 'las', 'que', 'una', 'para', 'con', 'por'}) >= 3: return 'es'
    return ''
# Fixed, not configurable: pages or queries matching child-abuse indicators are dropped unread and the site blocked.
ABUSE = re.compile(r'\b(child\s*porn\w*|c\.?p\.?\s*links?|cp[\s_-]*porn|pthc|jail\s*bait|preteen\s*(sex|nude|porn)|under\s*age\s*(sex|nude|porn)|'
                   r'lolita\s*(sex|nude|porn|bbs)|toddler\s*(sex|porn)|kid(s|die)?\s*porn|csam\s*(links?|shop|market|videos?))\b', re.I)


class BudgetSpent(Exception): pass


def load_blocklist(path):
    """Aman's own patterns (blocklist.txt): one regex per line, optional [category] prefix. Invalid lines stop the run."""
    rules = []
    p = Path(path)
    if not p.exists(): return rules
    for n, line in enumerate(p.read_text().splitlines(), 1):
        line = line.strip()
        if not line or line.startswith('#'): continue
        cat = 'custom'
        m = re.match(r'\[([a-z0-9_-]{1,32})\]\s*(.+)', line)
        if m: cat, line = m.group(1), m.group(2)
        try: rules.append((cat, re.compile(line, re.I)))
        except re.error as e: raise ValueError(f'{p.name} line {n}: not a valid regular expression ({e})')
    return rules


BLOCKLIST = load_blocklist(HERE / 'blocklist.txt')


# News, government, NGO and Wikipedia pages use the legal term when they report on crime. Only that term, and only on these
# sites or their official onion mirrors (sources.toml), is not a reason to block. Queries, other onion sites and all other
# patterns are never exempt.
LEGAL_TERM = re.compile(r'\bchild\s*porn(ography)?\b', re.I)
_SRC = HERE / 'sources.toml'
SOURCES = tomllib.loads(_SRC.read_text()) if _SRC.exists() else {}
REPORTING = tuple(d for k in ('official_tlds', 'outlet', 'ngo', 'reference') for d in SOURCES.get(k, []))


def reporting_site(url):
    sp = urlsplit(url or ''); h = (sp.hostname or '').lower()
    if h.endswith('.onion'): return any(h == d or h.endswith('.' + d) for d in SOURCES.get('onion_reporting', []))
    return sp.scheme == 'https' and any(h == d or h.endswith('.' + d) for d in REPORTING)


def blocked(text, url=''):
    """The category that blocks this text, or None. The fixed child-abuse list always applies first."""
    if ABUSE.search(LEGAL_TERM.sub(' ', text) if reporting_site(url) else text): return 'child-abuse'
    for cat, rx in BLOCKLIST:
        if rx.search(text): return cat
    return None


class NoDowngrade(urllib.request.HTTPRedirectHandler):
    """Follow http(s) redirects only; refuse https->http on clear web and refuse non-public/loopback IPs."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old, new = urlsplit(req.full_url), urlsplit(newurl)
        if new.scheme not in ('http', 'https') or not new.hostname:
            raise urllib.error.HTTPError(newurl, code, f'redirect to {new.scheme!r} refused', headers, fp)
        host = new.hostname.lower().strip('[]').rstrip('.')
        if not host.endswith('.onion') and host != 'searxng.cachy':
            if host == 'localhost' or host.endswith(('.local', '.cachy')):
                raise urllib.error.HTTPError(newurl, code, 'redirect to local host refused', headers, fp)
            import ipaddress
            try:
                if not ipaddress.ip_address(host).is_global:
                    raise urllib.error.HTTPError(newurl, code, 'redirect to non-public IP refused', headers, fp)
            except ValueError:
                pass
        if old.scheme == 'https' and new.scheme == 'http' and not host.endswith('.onion'):
            raise urllib.error.HTTPError(newurl, code, 'redirect from https to http refused', headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


STOP = {'which', 'what', 'that', 'this', 'with', 'from', 'they', 'them', 'have', 'does', 'other', 'someone', 'check', 'there', 'their', 'about', 'into', 'how', 'can', 'and', 'the', 'reach', 'safely', 'countries', 'readers'}


PUNCT = str.maketrans({'\u2018': "'", '\u2019': "'", '\u201a': "'", '\u201b': "'", '\u2032': "'", '\u00b4': "'", '`': "'",
                       '\u201c': '"', '\u201d': '"', '\u201e': '"', '\u2033': '"', '\u00ab': '"', '\u00bb': '"',
                       '\u2010': '-', '\u2011': '-', '\u2012': '-', '\u2013': '-', '\u2014': '-', '\u2212': '-',
                       '\u00a0': ' ', '\u202f': ' ', '\u2009': ' ', '\u200b': '', '\u00ad': '', '\u2026': '...'})


def clean_text(s):
    """Page text without the characters gate.py refuses: PDF line ends become newlines, other controls and bidi marks go."""
    s = re.sub(r'\r\n?|[\x85\u2028\u2029]', '\n', s)
    return re.sub(r'[\u061c\u202a-\u202e\u2066-\u2069]', '', re.sub(r'[\x00-\x08\x0b-\x1f\x7f-\x9f]', ' ', s))


def norm(s):
    """Text compared for verbatim quotes: case, whitespace and typographic quotes/dashes/spaces do not count."""
    return ' '.join(s.translate(PUNCT).split()).lower()


ONION_V3_RE = re.compile(r'https?://(?:[a-z0-9-]{1,63}\.)*[a-z2-7]{56}\.onion(?:/[^\s"\'<>]*)?', re.I)


def first_json(text):
    """The first complete JSON object in text; trailing extra braces or prose are ignored."""
    dec = json.JSONDecoder(); i = text.find('{')
    while i != -1:
        try: return dec.raw_decode(text, i)[0]
        except ValueError: i = text.find('{', i + 1)
    return None


def all_json(text):
    """All non-overlapping top-level JSON objects in text (used to detect multi-action turns)."""
    dec = json.JSONDecoder(); out = []; i = text.find('{')
    while i != -1:
        try:
            obj, end = dec.raw_decode(text, i)
            out.append(obj)
            i = text.find('{', end)
        except ValueError:
            i = text.find('{', i + 1)
    return out


def simhash64(text):
    """64-bit SimHash over normalized 3-word shingles (stdlib only) for mirror/clone detection."""
    words = re.findall(r'[a-z0-9]{2,}', norm(text))
    if len(words) < 6: return 0
    shingles = {' '.join(words[i:i + 3]) for i in range(len(words) - 2)}
    acc = [0] * 64
    for sh in shingles:
        h = int.from_bytes(hashlib.blake2b(sh.encode('utf-8'), digest_size=8).digest(), 'big')
        for b in range(64): acc[b] += 1 if (h >> b) & 1 else -1
    out = 0
    for b in range(64):
        if acc[b] > 0: out |= (1 << b)
    return out


def hamming(a, b):
    return (a ^ b).bit_count()


def chunk_text(text, size=800, overlap=120):
    """Split page text into paragraph-aligned chunks up to `size` chars with light overlap."""
    paras = [p.strip() for p in re.split(r'\n{2,}|\n', text) if p.strip()]
    if not paras: return []
    chunks, cur = [], ''
    for p in paras:
        while len(p) > size:
            if cur: chunks.append(cur); cur = ''
            cut = p.rfind(' ', 0, size)
            if cut < size // 2: cut = size
            chunks.append(p[:cut].strip())
            p = p[max(1, cut - overlap):].strip()
        if not cur: cur = p
        elif len(cur) + 1 + len(p) <= size: cur += '\n' + p
        else:
            chunks.append(cur)
            tail = cur[-overlap:].lstrip() if overlap else ''
            if tail and len(tail) + 1 + len(p) <= size:
                sp = tail.find(' ')
                if 0 < sp < len(tail) - 10: tail = tail[sp + 1:]
                cur = tail + '\n' + p
            else: cur = p
    if cur: chunks.append(cur)
    return chunks


def parse_onion_location(value):
    """Return a validated v3 .onion URL from an Onion-Location header/meta value, or None."""
    if not value: return None
    m = ONION_V3_RE.fullmatch(str(value).strip())
    return m.group(0)[:2000] if m else None


TRACKING_PARAMS = {'utm_source', 'utm_medium', 'utm_campaign', 'utm_term', 'utm_content', 'fbclid', 'gclid', 'mc_cid', 'mc_eid', 'ref', 'ref_src', 'igsh'}
DATE_RE = re.compile(r'(?:^|[^0-9])(20\d{2}-\d{2}-\d{2})(?:$|[^0-9])')


def canon_url(url):
    """Canonical dedupe key: lowercase host (strip www.), drop scheme/fragment/tracking params/trailing slash."""
    try:
        sp = urlsplit(str(url).strip())
        host = (sp.hostname or '').lower()
        if host.startswith('www.'): host = host[4:]
        path = (sp.path or '/').rstrip('/') or '/'
        q = urlencode([(k, v) for k, v in sorted(parse_qsl(sp.query, keep_blank_values=False)) if k.lower() not in TRACKING_PARAMS])
        return f'{host}{path}' + (f'?{q}' if q else '')
    except Exception:
        return str(url).rstrip('/').lower()


def source_tier(url, label=''):
    """Short authority tag from sources.toml: official/ngo/project/outlet/onion-verified/blog/forum/unknown."""
    h = (urlsplit(str(url)).hostname or '').lower()
    if h.endswith('.onion'): return 'onion, verified' if label == 'verified' else 'onion'
    def match(lst): return any(h == d or h.endswith('.' + d) for d in lst)
    for key in ('blog_forum', 'project', 'outlet', 'ngo'):
        if match(SOURCES.get(key, [])): return key.replace('_', '/')
    if any(h == t or h.endswith('.' + t) for t in SOURCES.get('official_tlds', [])): return 'official'
    return 'unknown'


TIER_BOOST = {'official': 1.5, 'ngo': 1.2, 'project': 1.2, 'outlet': 1.0, 'onion, verified': 1.3, 'blog/forum': -1.0, 'onion': 0.0, 'unknown': 0.0}


def extract_page_date(raw, doc=None):
    """Best-effort publication date (YYYY-MM-DD) from meta tags, time[datetime], or JSON-LD."""
    if doc:
        for m in doc.find_all('meta'):
            key = (m.get('property') or m.get('name') or m.get('itemprop') or '').lower()
            if key in ('article:published_time', 'og:published_time', 'datepublished', 'date', 'pubdate', 'dc.date', 'dc.date.issued'):
                hit = DATE_RE.search(m.get('content') or '')
                if hit: return hit.group(1)
        for t in doc.find_all('time'):
            hit = DATE_RE.search(t.get('datetime') or '')
            if hit: return hit.group(1)
    m = re.search(r'"datePublished"\s*:\s*"(20\d{2}-\d{2}-\d{2})', raw[:100000], re.I)
    return m.group(1) if m else ''


def fts_query(text):
    """Safe OR-joined SQLite FTS5 query from meaningful alphanumeric terms."""
    toks = []
    for w in re.findall(r'[A-Za-z0-9]{3,}', text.lower()):
        if w not in STOP and w not in toks: toks.append(w)
        if len(toks) >= 16: break
    return ' OR '.join(f'"{t}"' for t in toks)


class Scout:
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

    # ---------------------------------------------------------------- budget and logging
    def check_time(self):
        if self.clock() - self.t0 > self.budget['minutes'] * 60: raise BudgetSpent('time budget')

    def event(self, kind, **kw):
        self.events.append(dict(t=round(self.clock() - self.t0, 1), kind=kind, **kw))

    # ---------------------------------------------------------------- the three actions
    def _get_ssl_ctx(self):
        with self.lock:
            if self._ssl_ctx is None:
                ca = next((f for f in CA_FILES if os.path.isfile(f) and os.path.getsize(f) > 0), None)
                self._ssl_ctx = ssl.create_default_context(cafile=ca)
            return self._ssl_ctx

    def _http_get(self, url, timeout):
        ctx = self._get_ssl_ctx()                                                # cached certificate bundle & TLS context
        # Allow HTTP/HTTPS handlers only (never FileHandler/FTPHandler/DataHandler).
        opener = urllib.request.OpenerDirector()
        for h in (urllib.request.ProxyHandler(), urllib.request.UnknownHandler(),
                  urllib.request.HTTPHandler(), urllib.request.HTTPSHandler(context=ctx),
                  urllib.request.HTTPDefaultErrorHandler(), NoDowngrade(),
                  urllib.request.HTTPErrorProcessor(),       # without it no redirect is followed and 403/404 pages count as text
                  urllib.request.HTTPCookieProcessor(self.cookies)):
            opener.add_handler(h)
        req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept-Language': 'en-US,en;q=0.5',
                                                   'Accept': 'text/html,application/xhtml+xml,text/plain;q=0.9,application/json;q=0.8'})
        with opener.open(req, timeout=timeout) as r:
            ctype = (r.headers.get('Content-Type') or '').split(';')[0].strip().lower()
            allow_pdf = bool(self.extras and getattr(self.extras, 'pdf', None))
            if ctype and ctype not in TEXT_TYPES and not (allow_pdf and ctype == 'application/pdf'):
                raise ValueError(f'content type {ctype} not allowed (text only)')
            ol = parse_onion_location(r.headers.get('Onion-Location')) or ''
            data = r.read(PAGE_CAP + 1)
            if len(data) > PAGE_CAP: data = data[:PAGE_CAP]
            if data.startswith(b'\x1f\x8b'): data = zlib.decompressobj(31).decompress(data, PAGE_CAP)   # Wayback sends the original gzip body
            if ctype == 'application/pdf' or data.startswith(b'%PDF-'):
                if not allow_pdf: raise ValueError('content type application/pdf not allowed (text only)')
                extracted = self.extras.extract_pdf(data)
                if not extracted: raise ValueError('PDF contained no extractable text')
                return extracted, 'text/plain', len(data), r.geturl(), ol
            cs = r.headers.get_content_charset() or 'utf-8'
            return data.decode(cs, 'replace'), ctype, len(data), r.geturl(), ol

    def fetch(self, url):
        text, final = self._get(url)
        self._local.last_final = final
        return text

    def _get(self, url):
        """Thread-safe fetch: returns (text, final URL after redirects)."""
        sp = urlsplit(url)
        if sp.scheme not in ('http', 'https') or not sp.hostname: raise ValueError('only http(s) URLs')
        if sp.hostname in self.blocked_hosts: raise ValueError('site blocked')
        if self.bytes > self.budget['mbytes'] * 2**20: raise BudgetSpent('download budget')
        self.check_time()
        timeout = 90 if (self.network == 'tor') else 30
        got = self.fetch_raw(url, timeout)
        text, ctype, n = got[:3]
        ol = got[4] if len(got) > 4 else ''
        if ol:
            with self.lock: self._onion_locs[url] = ol
        with self.lock: self.bytes += n
        final = got[3] if len(got) > 3 and got[3] else url
        if ol and final != url:
            with self.lock: self._onion_locs[final] = ol
        return text, final       # final URL after redirects (e.g. an engine's click-through link)

    def prefetch(self, urls):
        """Start downloading pages in the background (at most PREFETCH at a time) so they are ready when read."""
        for u in urls:
            if u not in self.inflight and u not in self.pages and urlsplit(u).hostname not in self.blocked_hosts:
                self.inflight[u] = self.pool.submit(self._get, u)

    def _get_waiting(self, url):
        t = self.clock()
        try:
            fut = self.inflight.pop(url, None)
            return fut.result() if fut else self._get(url)
        finally:
            dt = self.clock() - t
            with self.lock: self.timing['net_wait_s'] += dt

    def order(self, question, cands):
        """Rank candidates with RRF + authority tier (sources.toml) + multi-engine consensus + cross-encoder."""
        kinds = list(dict.fromkeys(c['kind'] for c in cands))
        if len(kinds) > 1:                             # web and onion results each get their own places in the reranker
            lists = [self.order(question, [c for c in cands if c['kind'] == k]) for k in kinds]
            return [c for row in zip_longest(*lists) for c in row if c]
        base = rank(question, cands)
        rr = self.extras.rr if self.extras else None
        if not rr or len(base) < 2: return base
        cap = 24 if (self.extras and 'bge' in str(self.extras.status.get('reranker', '')).lower()) else 60
        top, rest = base[:cap], base[cap:]
        t = self.clock()
        try: sc = rr.score(question, [f"{c['title']}. {c['snippet']}"[:600] for c in top])
        except Exception as x: self.event('rerank_failed', why=f'{x.__class__.__name__}: {str(x)[:200]}'); return base
        self.event('reranked', n=len(top), seconds=round(self.clock() - t, 2))
        # Blend cross-encoder rank with base rank (RRF) + authority tier + consensus + verified/warning label.
        rr_order = sorted(range(len(top)), key=lambda i: -sc[i])
        rr_rank = {i: r for r, i in enumerate(rr_order)}
        adj = []
        for i, c in enumerate(top):
            tier = topic_tier(question, c)
            rrf = (2.0 / (20 + rr_rank[i])) + (0.4 / (20 + i))
            bonus = (0.015 * TIER_BOOST.get(tier, 0.0)
                     + 0.01 * (c.get('consensus', 1) - 1)
                     - (0.03 if c.get('marked') else 0.0))
            adj.append(rrf + bonus)
        return [c for _, c in sorted(zip(adj, top), key=lambda z: -z[0])] + rest

    def _ask_engine(self, e, query, params=None):
        """One request to one engine, counted in engine_health (probes and page 2 too; a spent budget is not the engine's fault)."""
        err = None
        try: return e.search(self.fetch, query, params=params) if params else e.search(self.fetch, query)
        except Exception as x: err = x; raise
        finally:
            if not isinstance(err, BudgetSpent):
                with self.lock: self.engine_health.setdefault(e.name, dict.fromkeys(E.HEALTH, 0))[E.outcome(err)] += 1

    def check_engines(self, probe='securedrop'):
        """Optional pre-run probe: skip engines that error out on a benign query.
        Only probes kinds that the job budget can actually use (avoids unnecessary Tor circuits on plain runs)."""
        usable_kinds = {k for k in ('web', 'onion') if self.budget.get('queries', {}).get(k, 0) > 0}
        active = [e for e in self.engines.values() if e.kind in usable_kinds]
        if not active: return {}
        def one(e):
            t = self.clock()
            try: res = self._ask_engine(e, probe); return e.name, len(res), None, round(self.clock() - t, 1)
            except Exception as x: return e.name, 0, f'{x.__class__.__name__}: {str(x)[:160]}', round(self.clock() - t, 1)
        with ThreadPoolExecutor(max_workers=len(active), thread_name_prefix='health') as pool:
            rows = list(pool.map(one, active))
        status = {}
        for name, n, err, sec in rows:
            status[name] = dict(ok=err is None, n=n, error=err, seconds=sec)
            if err:
                self.dead_engines.add(name); self.event('engine_unhealthy', engine=name, error=err, seconds=sec)
        return status

    def search(self, kind, query, params=None):
        cat = blocked(query)
        if cat: self.event('query_blocked', category=cat); self.blocked_counts[cat] = self.blocked_counts.get(cat, 0) + 1; return []
        engines = [e for e in self.engines.values() if e.kind == kind and e.name not in self.dead_engines]

        def one(e):                                   # runs in a thread: one engine, one query
            t = self.clock()
            try:
                res = self._ask_engine(e, query, params)
                # Auto page-2 fallback when page 1 returned fewer than 4 hits on a pageno-capable engine.
                if (len(res) < 4 and 'pageno' in (e.cfg.get('supports_params') or ())
                        and not (params and params.get('pageno')) and self.job.get('auto_page2', True)):
                    p2 = dict(params or {}, pageno=2)
                    try:
                        more = self._ask_engine(e, query, p2)
                        seen_u = {r['url'] for r in res}
                        res = res + [r for r in more if r['url'] not in seen_u]
                    except BudgetSpent: raise
                    except Exception: pass
                return res, None, t, self.clock()
            except BudgetSpent as x: return [], x, t, self.clock()
            except Exception as x: return [], f'{x.__class__.__name__}: {str(x)[:200]}', t, self.clock()

        t0 = self.clock()
        try:
          if len(engines) > 1:                          # all engines at once; results merged in engine order, not arrival order
            with ThreadPoolExecutor(max_workers=len(engines), thread_name_prefix='engine') as pool: answers = list(pool.map(one, engines))
          else: answers = [one(e) for e in engines]
        finally:
            dt = self.clock() - t0
            with self.lock: self.timing['net_wait_s'] += dt
        if len(engines) > 1: self.event('parallel_search', search=kind, engines=len(engines), seconds=round(self.clock() - t0, 1))
        merged, by_url = [], {}
        for e, (res, err, t, t_end) in zip(engines, answers):
            if isinstance(err, BudgetSpent): raise err
            kept = []
            for r in res:
                cat = blocked(r['title'] + ' ' + r['snippet'] + ' ' + r['url'], r['url'])
                if cat: self.blocked_counts[cat] = self.blocked_counts.get(cat, 0) + 1
                else: kept.append(r)
            res = kept
            self.searches.append(dict(round=self.round, kind=kind, engine=e.name, query=query, n=len(res), error=err,
                                      seconds=round(t_end - t, 1), results=res))
            for r in res:
                key = canon_url(r['url'])
                if key in by_url:
                    prev = by_url[key]
                    if e.name not in prev['engines']:
                        prev['engines'].append(e.name); prev['consensus'] = len(prev['engines'])
                    if not prev.get('snippet') and r.get('snippet'): prev['snippet'] = r['snippet']
                    if prev.get('label') != 'verified' and r.get('label') == 'verified': prev['label'] = 'verified'; prev['marked'] = False
                else:
                    item = dict(r, engines=[e.name], consensus=1)
                    by_url[key] = item; merged.append(item)
        return merged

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

    def llm_profile(self, task):
        temp, eff = LLM_PROFILES.get(task or '', (0.2, 'off'))
        if task in THINKING_TASKS and self.job.get('thinking_effort') in ('low', 'medium', 'high', 'xhigh', 'minimal'):
            eff = self.job['thinking_effort']
        return temp, eff

    # ---------------------------------------------------------------- Qwen
    def _relay_chat(self, messages, max_tokens, task=None):
        temp, eff = self.llm_profile(task)
        payload = {'model': MODEL, 'messages': messages, 'max_tokens': max_tokens, 'temperature': temp,
                   'reasoning_effort': eff, 'chat_template_kwargs': {'enable_thinking': eff != 'off'}}
        body = json.dumps(payload).encode()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))      # the relay is local, never proxied
        req = urllib.request.Request(RELAY, data=body, headers={'Content-Type': 'application/json'})
        with opener.open(req, timeout=900) as r: j = json.loads(r.read())
        u = j.get('usage') or {}
        return j['choices'][0]['message'].get('content') or '', u.get('prompt_tokens', 0), u.get('completion_tokens', 0)

    def _call_chat(self, msgs, max_tokens, task=None):
        if self.chat == self._relay_chat:
            return self._relay_chat(msgs, max_tokens, task=task)
        return self.chat(msgs, max_tokens)

    def ask(self, task, prompt, max_tokens=1500):
        """One JSON answer from Qwen. Retries once with the parse error; returns {} if it still fails."""
        sysmsg = ('You are the research scout of a privacy and journalism tool. You cannot browse or run anything yourself; '
                  'a program does that and shows you the results. Answer with ONE JSON object only, no prose, no code fences.')
        msgs = [{'role': 'system', 'content': sysmsg}, {'role': 'user', 'content': prompt}]
        for attempt in (1, 2):
            self.check_time()
            t = self.clock()
            try: text, pt, ct = self._call_chat(msgs, max_tokens, task=task)
            finally: self.timing['model_s'] += self.clock() - t
            self.calls += 1; self.tokens['prompt'] += pt; self.tokens['completion'] += ct
            self.transcript.write(json.dumps({'task': task, 'attempt': attempt, 'prompt': prompt[:20000], 'answer': text[:20000]}) + '\n')
            obj = first_json(text)
            if isinstance(obj, dict): return obj
            msgs += [{'role': 'assistant', 'content': text[:4000]}, {'role': 'user', 'content': 'That was not one valid JSON object. Reply again with only the JSON object.'}]
        self.event('bad_json', task=task); return {}

    # ---------------------------------------------------------------- steps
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

    def index_page(self, url, text):
        chs = chunk_text(text)
        self.page_chunks[url] = chs
        if chs:
            self.db.executemany('INSERT INTO chunks (url, idx, body) VALUES (?, ?, ?)',
                                [(url, i, c) for i, c in enumerate(chs)])

    def top_passages(self, query, url=None, limit=8, max_chars=PAGE_CHARS):
        """Return the highest-scoring passages for `query` (FTS5 BM25 + optional reranker), in document order."""
        hits = []
        fq = fts_query(query)
        if self.fts and fq:
            try:
                if url:
                    rows = self.db.execute(
                        'SELECT url, idx, body, bm25(chunks) AS sc FROM chunks WHERE chunks MATCH ? AND url = ? ORDER BY sc LIMIT ?',
                        (fq, url, max(limit * 3, 24))).fetchall()
                else:
                    rows = self.db.execute(
                        'SELECT url, idx, body, bm25(chunks) AS sc FROM chunks WHERE chunks MATCH ? ORDER BY sc LIMIT ?',
                        (fq, max(limit * 3, 24))).fetchall()
                hits = [(r[0], int(r[1]), r[2], -float(r[3])) for r in rows]
            except sqlite3.OperationalError:
                hits = []
        if not hits:
            qwords = {w for w in re.findall(r'[a-z0-9]{3,}', query.lower()) if w not in STOP}
            urls = [url] if url else list(self.page_chunks)
            for u in urls:
                for i, c in enumerate(self.page_chunks.get(u, [])):
                    cw = set(re.findall(r'[a-z0-9]{3,}', c.lower()))
                    sc = len(qwords & cw)
                    if sc > 0 or i == 0: hits.append((u, i, c, float(sc)))
            hits.sort(key=lambda x: (-x[3], x[1]))
            hits = hits[:max(limit * 3, 24)]
        rr = self.extras.rr if self.extras else None
        if rr and len(hits) > 1:
            cand = hits[:24]
            try:
                scs = rr.score(query, [h[2][:1000] for h in cand])
                hits = [(u, i, b, float(s)) for (u, i, b, _), s in sorted(zip(cand, scs), key=lambda z: -z[1])]
            except Exception as x:
                self.event('rerank_failed', why=f'passages: {x.__class__.__name__}: {str(x)[:160]}')
        picked, total = [], 0
        for h in hits:
            if len(picked) >= limit: break
            add = len(h[2]) + (7 if picked else 0)
            if picked and total + add > max_chars: continue
            picked.append(h); total += add
        if not picked and url and self.page_chunks.get(url):
            return self.page_chunks[url][0][:max_chars]
        picked.sort(key=lambda h: (h[0], h[1]))
        return '\n[...]\n'.join(h[2] for h in picked)[:max_chars]

    def _wayback_get(self, url):
        """Fetch the latest HTTP-200 Wayback snapshot for a blocked/dead clear-web page, capped per run."""
        with self.lock:
            if self.wayback_used >= WAYBACK_CAP: return None
            self.wayback_used += 1
        sp = urlsplit(url)
        if sp.scheme not in ('http', 'https') or not sp.hostname or sp.hostname.endswith('.onion'): return None
        if sp.hostname == 'web.archive.org' or sp.hostname in self.blocked_hosts: return None
        from urllib.parse import quote
        cdx_url = (f'https://web.archive.org/cdx/search/cdx?url={quote(url, safe="")}'
                   f'&output=json&limit=-1&fl=timestamp,original&filter=statuscode:200')
        try:
            cdx_raw, _ = self._get(cdx_url)
            rows = json.loads(cdx_raw)
            if not isinstance(rows, list) or len(rows) < 2 or len(rows[-1]) < 2: return None
            ts, orig = str(rows[-1][0]), str(rows[-1][1])
            if not re.fullmatch(r'\d{14}', ts) or not orig.startswith(('http://', 'https://')): return None
            wb_url = f'https://web.archive.org/web/{ts}id_/{orig}'
            body, final = self._get(wb_url)
            date_str = f'{ts[:4]}-{ts[4:6]}-{ts[6:8]}'
            return body, final, date_str
        except BudgetSpent: raise
        except Exception: return None

    def load(self, cand):
        """Fetch and parse one page (onion https -> http retry). Returns (page, text, doc) or None; logs why it failed."""
        url = cand['url']; self.outcome[url] = 'skipped'
        tries = [url]
        sp = urlsplit(url); onion = (sp.hostname or '').endswith('.onion')
        if sp.scheme == 'https' and onion:
            tries.append('http://' + url[len('https://'):])      # many onion sites serve plain http only (Tor already encrypts)
        if sp.scheme == 'http' and not onion and self.network == 'tor':
            # Fail closed on clear-web plaintext http over Tor: an exit relay can read or alter it. Rely on HTTPS or Wayback CDX.
            tries = ['https://' + url[len('http://'):]]
        raw = None; archive_date = None
        for u in tries:
            try:
                got, final = self._get_waiting(u)
                fin = urlsplit(final)
                if final != u:
                    if fin.scheme not in ('http', 'https') or not fin.hostname:
                        raise ValueError(f'redirect to non-http(s) scheme refused: {fin.scheme}')
                    if fin.hostname in self.blocked_hosts: raise ValueError('redirect to a blocked site')
                    self.event('redirected', url=u[:200], to=final[:200]); u = final
                    onion = fin.hostname.lower().endswith('.onion')
                raw = got; url = u
                if u.startswith('http://') and not onion and self.network == 'tor': self.event('insecure_http', url=u)
                break
            except BudgetSpent: raise
            except Exception as x: self.event('fetch_failed', url=u, why=f'{x.__class__.__name__}: {str(x)[:200]}')
        # Wayback CDX fallback for dead/Tor-blocked clear-web pages (same network mode; never mixes WARP and Tor).
        if raw is None and not onion and self.job.get('wayback_fallback', True):
            wb = self._wayback_get(cand['url'])
            if wb:
                raw, url, archive_date = wb
                self.archived_pages += 1
                self.event('archive_fallback', url=cand['url'][:200], archive_date=archive_date, archive_url=url[:200])
        if raw is None: self.outcome[cand['url']] = 'could not be loaded'; return None
        # Post-redirect deduplication: Excavator click-throughs and aliases can land on an already-read URL.
        if url in self.pages or any(url.rstrip('/').lower() == p.rstrip('/').lower() for p in self.pages):
            self.event('duplicate_url_skipped', url=url[:200]); return None
        doc = minidom.parse(raw) if '<' in raw[:2000] else None
        title = (doc.find('title').text() if doc and doc.find('title') else cand['title'])[:300]
        if archive_date: title = f'[Archived {archive_date}] {title}'[:300]
        text = doc.find('body').text('\n') if doc and doc.find('body') else (doc.text('\n') if doc else raw)
        if doc and len(' '.join(text.split())) < MIN_TEXT:                # forums (Discourse) keep the readable page in <noscript>
            text = '\n'.join([text] + [n.text('\n') for n in doc.find_all('noscript')]).strip()
        title, text = clean_text(title), clean_text(text)
        cat = blocked(title + ' ' + text, url)                                 # scan the full page text, not just the first 20k chars
        if cat:
            self.blocked_counts[cat] = self.blocked_counts.get(cat, 0) + 1
            self.outcome[cand['url']] = 'blocked'
            self.blocked_hosts.add(urlsplit(url).hostname); self.event('page_blocked', host=urlsplit(url).hostname, category=cat); return None
        if len(' '.join(text.split())) < MIN_TEXT:
            self.outcome[cand['url']] = 'could not be loaded'
            self.event('fetch_failed', url=url, why='almost no text (JavaScript-only or error page)'); return None
        meta_date = extract_page_date(raw, doc); meta_author = ''; meta_lang = ''
        if doc and self.extras and self.extras.trafilatura:           # main text only: no menus, footers or cookie banners
            meta = self.extras.extract_meta(raw, url) if hasattr(self.extras, 'extract_meta') else None
            main = meta['text'] if meta else self.extras.clean(raw, url)
            if meta:
                meta_date = meta_date or meta.get('date') or ''
                meta_author = meta.get('author') or ''
                meta_lang = meta.get('lang') or ''
            n_main, n_full = len(' '.join((main or '').split())), len(' '.join(text.split()))
            if n_main >= MIN_TEXT and n_main >= 0.3 * n_full: text = clean_text(main); self.cleaned += 1   # not when it throws away most of the page (lists, directories)
        if not meta_lang: meta_lang = detect_lang(text)
        # Near-duplicate / mirror collapse (e.g. cloned .onion sites).
        sh = simhash64(text) if len(text) >= 400 else 0
        if sh:
            for prev_url, prev_sh in self.seen_simhashes.items():
                if urlsplit(prev_url).hostname != urlsplit(url).hostname or prev_url != url:
                    dist = hamming(sh, prev_sh)
                    if dist <= 6:
                        self.mirrors_skipped += 1
                        self.event('mirror_skipped', url=url[:200], same_as=prev_url[:200], dist=dist)
                        return None
            self.seen_simhashes[url] = sh
        with self.lock:
            ol = self._onion_locs.pop(url, None) or self._onion_locs.pop(cand['url'], None)
        if not ol and doc:
            for m in doc.find_all('meta'):
                if (m.get('http-equiv') or '').lower() == 'onion-location':
                    ol = parse_onion_location(m.get('content'))
                    if ol: break
        if ol:
            self.event('onion_location', url=url[:200], onion=ol)
            if not hasattr(self, 'discovered_onions'): self.discovered_onions = []
            if self.network == 'tor' and ol not in self.pages and all(d['url'] != ol for d in self.discovered_onions):
                self.discovered_onions.append(dict(url=ol, title=f'{title} (official Onion-Location)', snippet='',
                                                   kind='onion', label='verified', engine='onion-location', marked=False, consensus=2))
        sha = hashlib.sha256(raw.encode('utf-8', 'replace')).hexdigest()
        page = dict(url=url, title=title, sha256=sha, fetched=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), kind=cand['kind'],
                    label=cand['label'], engine=cand['engine'], chars=len(text), norm=norm(text),
                    simhash=f'{sh:016x}' if sh else '', onion_location=ol or '', archive_date=archive_date or '',
                    published=meta_date or archive_date or '', author=meta_author[:120], lang=meta_lang[:16],
                    tier=source_tier(url, cand.get('label', '')))
        self.pages[url] = page; self.outcome[cand['url']] = 'read'
        self.db.execute('INSERT INTO pages VALUES (?, ?, ?)', (url, title, text))
        self.index_page(url, text)
        return page, text, doc

    def record_exit_ip(self):
        """Best-effort exit IP check once per run (logged in run.json & gate.md; never fatal)."""
        url = 'https://check.torproject.org/api/ip' if self.network == 'tor' else 'https://api.ipify.org?format=json'
        try:
            body, _, _ = self.fetch_raw(url, 15)[:3]
            d = json.loads(body)
            ip = str(d.get('IP') or d.get('ip') or '').strip()
            if re.fullmatch(r'[0-9a-fA-F.:]{3,45}', ip):
                self.exit_ip = ip
                self.event('exit_ip', ip=ip, network=self.network)
        except Exception as x:
            self.event('exit_ip_failed', why=f'{x.__class__.__name__}: {str(x)[:100]}')
        return self.exit_ip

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

    # ---------------------------------------------------------------- the loop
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

    def save_state(self, path=None):
        """Save resumable engine state (pages metadata, notes, queries, counters) to state.json."""
        p = Path(path or (self.out / 'state.json'))
        st = dict(
            version=2, question=self.job['question'], network=self.network, round=self.round,
            used=self.used, bytes=self.bytes, calls=self.calls, tokens=self.tokens,
            notes=self.notes, searches=self.searches,
            pages={u: {k: v for k, v in pg.items() if k != 'norm'} for u, pg in self.pages.items()},
            blocked_hosts=sorted(self.blocked_hosts), dead_engines=sorted(self.dead_engines),
            rejected_quotes=self.rejected_quotes, unsupported=self.unsupported,
            mirrors_skipped=self.mirrors_skipped, archived_pages=self.archived_pages,
        )
        p.write_text(json.dumps(st, ensure_ascii=False, indent=1))
        return p

    def write(self, rep, status):
        self.pool.shutdown(wait=False, cancel_futures=True)
        def jl(name, rows):
            with open(self.out / name, 'w') as f:
                for r in rows: f.write(json.dumps(r, ensure_ascii=False) + '\n')
        jl('dossier.jsonl', self.notes)
        jl('searches.jsonl', self.searches)
        jl('pages.jsonl', [{k: v for k, v in p.items() if k != 'norm'} for p in self.pages.values()])
        if self.job.get('export_snapshots', True):
            # Cap total snapshots.jsonl under gate.py's 20 MiB limit (19 MiB budget margin).
            snap_cap = 19 * 2**20
            used_b = 0
            snaps = []
            for p in self.pages.values():
                row = self.db.execute('SELECT body FROM pages WHERE url = ?', (p['url'],)).fetchone()
                txt = row[0] if row else '\n'.join(self.page_chunks.get(p['url'], []))
                rec = json.dumps({'page_sha256': p['sha256'], 'url': p['url'], 'text': txt}, ensure_ascii=False) + '\n'
                nb = len(rec.encode('utf-8'))
                if used_b + nb > snap_cap:
                    rem = max(0, snap_cap - used_b - 512)
                    if rem < 200:
                        self.event('snapshot_cap_reached', total_bytes=used_b)
                        break
                    txt = txt.encode('utf-8')[:rem].decode('utf-8', 'ignore')
                    rec = json.dumps({'page_sha256': p['sha256'], 'url': p['url'], 'text': txt, 'truncated': True}, ensure_ascii=False) + '\n'
                    nb = len(rec.encode('utf-8'))
                snaps.append(rec); used_b += nb
            (self.out / 'snapshots.jsonl').write_text(''.join(snaps), 'utf-8')
        (self.out / 'report.md').write_text(rep)
        run = dict(unread=self.unread, dossier_version=DOSSIER_VERSION, question=self.job['question'], profile=self.job.get('profile', 'short'),
                   network=self.network, exit_ip=self.exit_ip, status=status,
                   budget=self.budget, rounds=self.round, used_queries=self.used, pages=len(self.pages), notes=len(self.notes),
                   rejected_quotes=self.rejected_quotes, unsupported_notes=self.unsupported, mbytes=round(self.bytes / 2**20, 2), model_calls=self.calls,
                   tokens=self.tokens, seconds=round(self.clock() - self.t0, 1), engines=sorted(self.engines),
                   engine_errors=self.engine_errors, engine_health=self.engine_health, events=self.events, blocked_hosts=sorted(self.blocked_hosts),
                   blocked_by_category=self.blocked_counts, blocklist_rules=len(BLOCKLIST),
                   timing=dict(model_s=round(self.timing['model_s'], 1), net_wait_s=round(self.timing['net_wait_s'], 1),
                               other_s=round(max(0.0, self.clock() - self.t0 - self.timing['model_s'] - self.timing['net_wait_s']), 1)),
                   extras=(self.extras.status if self.extras else {'extras': 'off'}), pages_cleaned=self.cleaned,
                   dead_engines=sorted(self.dead_engines), mirrors_skipped=self.mirrors_skipped,
                   archived_pages=self.archived_pages)
        (self.out / 'run.json').write_text(json.dumps(run, indent=1))
        self.transcript.close()


def per_round_ok(out, k): return sum(1 for kk, _ in out if kk == k) < 4


SHORT_ONION = re.compile(r'https?://([a-z2-7]{4,})\.{3,}([a-z2-7]{4,})\.onion')


def full_address(cands):
    """Excavator gives a click-through link (often 502) and a shortened address. Use the full address another engine found."""
    hosts = {h for c in cands for h in re.findall(r'[a-z2-7]{56}(?=\.onion)', urlsplit(c['url']).hostname or '')}
    for c in cands:
        m = SHORT_ONION.match(c.get('snippet') or '') if c.get('engine') == 'excavator' else None
        host = next((h for h in hosts if h.startswith(m[1]) and h.endswith(m[2])), None) if m else None
        yield dict(c, url=f'http://{host}.onion/') if host else c


def dedupe(cands):
    by_key, out = {}, []
    for c in full_address(cands):
        key = canon_url(c['url'])
        if key in by_key:
            prev = by_key[key]
            engs = set(prev.get('engines') or [prev.get('engine', '')])
            new_engs = set(c.get('engines') or [c.get('engine', '')])
            merged_engs = sorted(e for e in (engs | new_engs) if e)
            prev['engines'] = merged_engs; prev['consensus'] = len(merged_engs)
            if not prev.get('snippet') and c.get('snippet'): prev['snippet'] = c['snippet']
            if prev.get('label') != 'verified' and c.get('label') == 'verified': prev['label'] = 'verified'; prev['marked'] = False
        else:
            item = dict(c)
            engs = sorted(set(item.get('engines') or ([item['engine']] if item.get('engine') else [])))
            item['engines'] = engs; item['consensus'] = max(1, len(engs))
            by_key[key] = item; out.append(item)
    return out


# Words that say where to look, not what about; "onion" alone must not make a SecureDrop entry look relevant.
GENERIC = STOP | {'the', 'and', 'for', 'onion', 'onions', 'tor', 'dark', 'deep', 'web', 'darkweb', 'darknet', 'site', 'sites', 'website',
                  'websites', 'page', 'pages', 'link', 'links', 'official', 'http', 'https', 'www', 'com', 'org', 'search', 'find'}


def on_topic(question, c):
    """Does the result share a subject word with the question? SecureDrop entries also match questions on whistleblowing."""
    text = (c['title'] + ' ' + c.get('snippet', '')).lower()
    q = set(re.findall(r'\w{3,}', question.lower())) - GENERIC
    return bool(q & set(re.findall(r'\w{3,}', text))) or ('securedrop' in text and bool(re.search(r'whistlebl|journalis|newsroom|newspaper', question.lower())))


def topic_tier(question, c):
    tier = source_tier(c['url'], c.get('label', ''))
    return 'onion' if tier == 'onion, verified' and not on_topic(question, c) else tier


def rank(question, cands):
    """First-pass ranking: word overlap + authority tier (sources.toml) + engine consensus + verified/warning."""
    words = set(re.findall(r'\w{3,}', question.lower())); words = (words - GENERIC) or words
    def score(c):
        t = set(re.findall(r'\w{3,}', (c['title'] + ' ' + c['snippet']).lower()))
        tier = topic_tier(question, c)
        return (len(words & t) + (2 if tier == 'onion, verified' else 0) - (2 if c['marked'] else 0)
                + (c.get('consensus', 1) - 1) + TIER_BOOST.get(tier, 0.0))
    return sorted(cands, key=score, reverse=True)


if __name__ == '__main__':
    job = json.loads(Path(sys.argv[1]).read_text())
    drv = job.get('driver', 'script')
    if drv == 'agent':
        import agent_scout
        status = agent_scout.AgentScout(job, sys.argv[2]).run()
    elif drv == 'hybrid':
        import agent_scout
        status = agent_scout.HybridScout(job, sys.argv[2]).run()
    else:
        status = Scout(job, sys.argv[2]).run()
    print('SCOUT', status)
