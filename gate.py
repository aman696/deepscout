"""Host-side gate for a scout's export. Everything from the scout VM is untrusted.

Checks: only the expected files; size caps; strict schema per record; text only (no control characters, no long base64
runs, no binary/program signatures, no private keys or common API-token shapes); URLs http(s) only; every note marked
verified; report citations must name existing notes. Bad records are removed and listed, not silently fixed.
Writes gate.json (machine) and gate.md (for Aman's review) next to the export; the clean dossier goes to clean/.
"""
import hashlib, json, re, shutil, sys, tomllib
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit

FILES = {'dossier.jsonl': 5 * 2**20, 'searches.jsonl': 10 * 2**20, 'pages.jsonl': 5 * 2**20, 'report.md': 512 * 2**10,
         'run.json': 2**20, 'transcript.jsonl': 40 * 2**20, 'snapshots.jsonl': 20 * 2**20}
CTRL = re.compile(r'[\x00-\x08\x0b-\x0d\x0e-\x1f\x7f-\x9f\u061c\u2028-\u202e\u2066-\u2069]')
# Strip LRM/RLM (U+200E/U+200F) at render time only: they occur normally in Arabic/Hebrew/Persian web text.
RENDER_CTRL = re.compile(r'[\x00-\x08\x0b-\x0d\x0e-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069\ufeff]')
B64 = re.compile(r'[A-Za-z0-9+/=_-]{200,}')
MAGIC = re.compile(r'\x7fELF|This program cannot be run in DOS mode|^#!\s*/|PK\x03\x04|%PDF-')
SECRETS = [('private key', re.compile(r'-----BEGIN [A-Z ]*PRIVATE KEY-----')),
           ('AWS key', re.compile(r'\b(?:AKIA|ASIA)[0-9A-Z]{16}\b')),
           ('GitHub token', re.compile(r'\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,})\b')),
           ('GitLab token', re.compile(r'\bglpat-[A-Za-z0-9_-]{20,}\b')),
           ('HF token', re.compile(r'\bhf_[A-Za-z0-9]{20,}\b')),
           ('npm token', re.compile(r'\bnpm_[A-Za-z0-9]{20,}\b')),
           ('Slack token', re.compile(r'\bxox[abprs]-[A-Za-z0-9-]{10,}')),
           ('API key (sk-)', re.compile(r'\bsk-[A-Za-z0-9_-]{20,}')),
           ('Google API key', re.compile(r'\bAIza[0-9A-Za-z_-]{35}\b'))]
NOTE_KEYS = {'id': int, 'claim': str, 'quote': str, 'url': str, 'title': str, 'page_sha256': str, 'fetched': str, 'kind': str,
             'label': str, 'net': str, 'round': int, 'verified': bool}
OPTIONAL_NOTE_KEYS = {'published': str, 'lang': str, 'translation': str, 'tier': str}
STALE_YEARS = 2
ENGINES = sorted(p.parent.name for p in (Path(__file__).resolve().parent / 'engines').glob('*/engine.toml'))   # the host's plug-ins
HEALTH_MAX = 10_000        # far above any real run
ISO_FETCHED_RE = re.compile(r'^\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:?\d{2})?)?$')
ZW_STRIP = re.compile(r'[\u200b-\u200f\u00ad\ufeff]')
# The content stop-list is enforced here too: the scout VM is untrusted, so its own filter is not enough.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from scout import LEGAL_TERM, blocked, norm    # noqa: E402  (host copies of scout.py and blocklist.txt, not the VM's)
from engines import HEALTH                     # noqa: E402
CAPS = {'claim': 2000, 'quote': 4000, 'url': 2000, 'title': 300, 'fetched': 32, 'published': 32, 'lang': 16, 'translation': 2000, 'tier': 24}
_SRC = Path(__file__).resolve().parent / 'sources.toml'
SOURCES = tomllib.loads(_SRC.read_text()) if _SRC.exists() else {}
WORD = re.compile(r'[a-z0-9]{4,}')
STOPW = {'that', 'this', 'with', 'from', 'they', 'their', 'have', 'been', 'which', 'what', 'when', 'were', 'will', 'also',
         'into', 'than', 'such', 'some', 'more', 'most', 'other', 'these', 'those', 'about', 'there', 'where', 'while', 'does',
         'used', 'using', 'uses', 'page', 'site', 'states', 'says', 'said', 'according', 'only', 'very', 'many', 'each'}


def source_tag(url, label=''):
    """official / outlet / ngo / project / blog/forum / onion / onion, verified / unknown (lists in sources.toml)."""
    h = (urlsplit(url).hostname or '').lower()
    if h.endswith('.onion'): return 'onion, verified' if label == 'verified' else 'onion'
    def match(lst): return any(h == d or h.endswith('.' + d) for d in lst)
    for key in ('blog_forum', 'project', 'outlet', 'ngo'):
        if match(SOURCES.get(key, [])): return key.replace('_', '/')
    if any(h == t or h.endswith('.' + t) for t in SOURCES.get('official_tlds', [])): return 'official'
    return 'unknown'


def terms(t): return {w for w in WORD.findall(str(t).lower()) if w not in STOPW}


def _canon_host(url):
    h = (urlsplit(url).hostname or '').lower()
    return h[4:] if h.startswith('www.') else h


def cross_check(notes):
    """For each note: the OTHER sites that have a note saying much the same (shared key words). Same-site notes don't count."""
    def names(t): return {w.lower() for w in re.findall(r"(?<![\w-])[A-Z][A-Za-z0-9&'-]{2,}|\d[\d,.]*", str(t)) if len(w) > 1}
    tt = [(n, _canon_host(n['url']), terms(n['claim']), names(n['claim']), f"{n['claim']} {n['quote']}".lower()) for n in notes]
    out = {}
    for n, h, a, na, ta in tt:
        others = set()
        for m, h2, b, nb, tb in tt:
            if h2 == h or len(a) < 3 or len(b) < 3: continue
            if n.get('page_sha256') and n.get('page_sha256') == m.get('page_sha256'): continue   # mirrored page is not independent confirmation
            inter = len(a & b)
            # same key words AND the same names/numbers: "Guardian runs X" does not confirm "ProPublica runs X"
            if inter >= 3 and inter / min(len(a), len(b)) >= 0.6 and all(x in tb for x in na) and all(x in ta for x in nb): others.add(h2)
        out[n['id']] = sorted(others)
    return out


NAME = re.compile(r"(?<![\w-])([A-Z][A-Za-z0-9&'.-]{2,}|\d[\d,.]*\d|\d)")
NEG_RE = re.compile(r"\b(not|never|no|none|cannot|can't|doesn't|don't|didn't|won't|isn't|aren't|wasn't|weren't|without|unavailable|forbidden)\b", re.I)


def find_contradictions(notes):
    """Flag pairs of notes sharing key terms/entities where one asserts a negation and the other does not."""
    tt = [(n, urlsplit(n['url']).hostname, terms(n['claim']), bool(NEG_RE.search(n['claim']))) for n in notes]
    out, seen = [], set()
    for i, (n, h, a, neg_a) in enumerate(tt):
        for j in range(i + 1, len(tt)):
            m, h2, b, neg_b = tt[j]
            if neg_a == neg_b or len(a) < 3 or len(b) < 3: continue
            inter = len(a & b)
            if inter >= 3 and inter / min(len(a), len(b)) >= 0.6:
                pair = (n['id'], m['id'])
                if pair not in seen:
                    seen.add(pair)
                    out.append(dict(notes=[f'n{n["id"]}', f'n{m["id"]}'], sites=[h, h2],
                                    claims=[n['claim'][:200], m['claim'][:200]]))
    return out


def report_check(report, notes, question=''):
    """Sentences of the report that state facts without a citation, name things missing from the cited notes,
    or flip negation polarity relative to every note they cite."""
    by_id = {f'n{n["id"]}': n for n in notes}
    q = str(question).lower(); issues = []
    for raw in re.split(r'(?<=[.!?])\s+|\n+', report):
        sent = raw.strip()
        if not sent or sent.startswith('#') or len(sent) < 25: continue
        cites = re.findall(r'\[(n\d+)\]', sent)
        plain = re.sub(r'\[(n\d+|removed|unverified)\]', ' ', sent)
        plain = re.sub(r'[*_`>#|]', ' ', plain).strip(' -•')
        found = [m.group(1).rstrip('.,') for m in NAME.finditer(plain) if m.start() > 0]     # the sentence's first word is often just capitalised
        if not cites:
            if found: issues.append(dict(why='no citation', sentence=sent[:400]))
            continue
        cited = [by_id[c] for c in cites if c in by_id]
        known = ' '.join(f"{n['claim']} {n['quote']} {n['title']} {n['url']}" for n in cited).lower()
        missing = sorted({w for w in found if w.lower() not in known and w.lower() not in q})
        if missing: issues.append(dict(why='not in the cited notes', sentence=sent[:400], terms=missing[:10]))
        elif cited and bool(NEG_RE.search(plain)) != any(bool(NEG_RE.search(f"{n['claim']} {n['quote']}")) for n in cited) and bool(NEG_RE.search(plain)):
            issues.append(dict(why='negation not in cited notes', sentence=sent[:400]))
    return issues


def text_problem(s):
    if CTRL.search(s): return 'control characters'
    if B64.search(s): return 'long encoded blob'
    if MAGIC.search(s): return 'binary or program signature'
    for name, rx in SECRETS:
        if rx.search(s): return f'looks like a secret ({name})'
    return None


def check_note(n):
    if not isinstance(n, dict): return 'wrong fields'
    keys = set(n)
    req = set(NOTE_KEYS)
    if not req <= keys or keys - req - set(OPTIONAL_NOTE_KEYS): return 'wrong fields'
    for k, t in NOTE_KEYS.items():
        if not isinstance(n[k], t) or (t is int and isinstance(n[k], bool)): return f'{k}: wrong type'
    for k, t in OPTIONAL_NOTE_KEYS.items():
        if k in n and not isinstance(n[k], t): return f'{k}: wrong type'
    for k, cap in CAPS.items():
        if k in n and len(n[k]) > cap: return f'{k}: too long'
    sp = urlsplit(n['url'])
    if sp.scheme not in ('http', 'https') or not sp.hostname or '\r' in n['url'] or '\n' in n['url']: return 'url: not http(s)'
    if not ISO_FETCHED_RE.fullmatch(n['fetched'].strip()): return 'fetched: bad ISO-8601 date'
    if not re.fullmatch(r'[0-9a-f]{64}', n['page_sha256']): return 'page_sha256: bad'
    if n['kind'] not in ('web', 'onion') or n['net'] not in ('warp', 'tor', 'internet'): return 'kind/net: bad'
    if n['verified'] is not True: return 'quote not verified against the page'
    check_fields = [n['claim'], n['quote'], n['title'], n['url']] + ([n['translation']] if 'translation' in n else [])
    cat = blocked(ZW_STRIP.sub('', ' '.join(check_fields)), n['url'])
    if cat: return f'block-list ({cat})'
    for k in ('claim', 'quote', 'title', 'url', 'fetched', 'translation', 'published', 'lang', 'tier'):
        if k not in n: continue
        p = text_problem(n[k])
        if p: return f'{k}: {p}'
    return None


def page_year(date_str):
    m = re.match(r'^(\d{4})', str(date_str or '').strip())
    return int(m.group(1)) if m else None


def gate(raw, out=None, require_snapshots=True, minicheck=False, minicheck_scorer=None):
    raw = Path(raw); out = Path(out or raw.parent / 'clean')
    res = dict(ok=True, refused=[], files={}, unexpected=[])
    for f in sorted(raw.iterdir()) if raw.exists() else []:
        if f.name not in FILES: res['unexpected'].append(f.name)
    for name, cap in FILES.items():
        p = raw / name
        if not p.exists(): res['files'][name] = 'missing'; continue
        if p.is_symlink() or not p.is_file(): res['files'][name] = 'not a regular file'; res['ok'] = False; continue
        if p.stat().st_size > cap: res['files'][name] = f'over {cap} bytes'; res['ok'] = False; continue
        res['files'][name] = p.stat().st_size
    if res['unexpected']: res['ok'] = False
    for req_file in ('dossier.jsonl', 'run.json'):
        if not isinstance(res['files'].get(req_file), int):
            res['refused'].append(dict(file=req_file, why='missing required file'))
            res['ok'] = False
    snapshots = {}; page_texts = []
    has_snapshots = isinstance(res['files'].get('snapshots.jsonl'), int)
    if has_snapshots:
        for li, line in enumerate((raw / 'snapshots.jsonl').read_text('utf-8', 'replace').splitlines(), 1):
            if not line.strip(): continue
            try:
                sn = json.loads(line)
            except ValueError:
                res['refused'].append(dict(file='snapshots.jsonl', line=li, why='not JSON'))
                res['ok'] = False
                continue
            if not isinstance(sn, dict) or not isinstance(sn.get('page_sha256'), str) or not isinstance(sn.get('text'), str):
                res['refused'].append(dict(file='snapshots.jsonl', line=li, why='bad schema'))
                continue
            sha_k = sn['page_sha256']
            if sha_k in snapshots:
                res['refused'].append(dict(file='snapshots.jsonl', line=li, why='duplicate page_sha256'))
                res['ok'] = False
                continue
            cat = blocked(ZW_STRIP.sub('', sn['text']), str(sn.get('url') or ''))
            tp = text_problem(sn['text'])
            if cat or tp:
                res['refused'].append(dict(file='snapshots.jsonl', line=li, why=f'block-list ({cat})' if cat else tp))
                continue
            snapshots[sha_k] = (norm(sn['text']), str(sn.get('url') or ''))
            su = urlsplit(str(sn.get('url') or ''))
            if su.scheme in ('http', 'https') and su.hostname and len(sn['url']) <= CAPS['url'] and not text_problem(sn['url']):
                page_texts.append(dict(url=sn['url'], text=RENDER_CTRL.sub('', sn['text'])))
    notes = []
    if isinstance(res['files'].get('dossier.jsonl'), int):
        for i, line in enumerate((raw / 'dossier.jsonl').read_text('utf-8', 'replace').splitlines(), 1):
            if not line.strip(): continue
            try: n = json.loads(line)
            except ValueError: res['refused'].append(dict(file='dossier.jsonl', line=i, why='not JSON')); continue
            why = check_note(n)
            if not why and require_snapshots and not has_snapshots:
                why = 'snapshots.jsonl missing — cannot re-verify quote on host'
                res['ok'] = False
            elif not why and has_snapshots:
                snap = snapshots.get(n['page_sha256'])
                if snap is None: why = 'no exported page snapshot for page_sha256'
                elif snap[1] and snap[1] != n['url']: why = 'snapshot url mismatch'
                elif norm(n['quote']) not in snap[0]: why = 'quote not found in exported page snapshot'
            if why: res['refused'].append(dict(file='dossier.jsonl', line=i, why=why, url=str(n.get('url', ''))[:200] if isinstance(n, dict) else ''))
            else: notes.append(n)
    ids = {f'n{n["id"]}' for n in notes}
    report = ''
    if isinstance(res['files'].get('report.md'), int):
        report = (raw / 'report.md').read_text('utf-8', 'replace')
        # The report may use the legal term only if an accepted note from a reporting site does.
        src = next((n['url'] for n in notes if LEGAL_TERM.search(n['claim'] + ' ' + n['quote'])), '')
        cat = blocked(ZW_STRIP.sub('', report), src)
        p = text_problem(report) or (f'block-list ({cat})' if cat else None)
        if p:
            res['refused'].append(dict(file='report.md', why=p))
            res['ok'] = False
            report = ''
        else: report = re.sub(r'\[(n\d+)\]', lambda m: m.group(0) if m.group(1) in ids else '[removed]', report)
    run = {}
    if isinstance(res['files'].get('run.json'), int):
        run_raw = (raw / 'run.json').read_text('utf-8', 'replace')
        def _has_ctrl(v):
            if isinstance(v, str): return bool(CTRL.search(v))
            if isinstance(v, dict): return any(_has_ctrl(k) or _has_ctrl(x) for k, x in v.items())
            if isinstance(v, list): return any(_has_ctrl(x) for x in v)
            return False
        if CTRL.search(run_raw):
            res['refused'].append(dict(file='run.json', why='control characters'))
            res['ok'] = False
        try:
            parsed_run = json.loads(run_raw)
            if isinstance(parsed_run, dict):
                run = parsed_run
                if _has_ctrl(run) and not any(r.get('file') == 'run.json' and r.get('why') == 'control characters' for r in res['refused']):
                    res['refused'].append(dict(file='run.json', why='control characters'))
                    res['ok'] = False
            else:
                res['refused'].append(dict(file='run.json', why='not a JSON object')); res['ok'] = False
        except ValueError:
            res['refused'].append(dict(file='run.json', why='not JSON')); res['ok'] = False
    if isinstance(run.get('notes'), int) and not isinstance(run.get('notes'), bool) and run['notes'] > 0 and not notes:
        res['refused'].append(dict(file='dossier.jsonl', why='run.json claims notes > 0 but no valid notes remain'))
        res['ok'] = False
    if require_snapshots and not has_snapshots:
        res['refused'].append(dict(file='snapshots.jsonl', why='missing required file'))
        res['ok'] = False
    pages_meta = {}
    if isinstance(res['files'].get('pages.jsonl'), int):
        for line in (raw / 'pages.jsonl').read_text('utf-8', 'replace').splitlines():
            if not line.strip(): continue
            try:
                pg = json.loads(line)
                if isinstance(pg, dict) and isinstance(pg.get('url'), str): pages_meta[pg['url']] = pg
            except ValueError:
                pass
    import time as _time
    ref_year = _time.gmtime().tm_year
    stale_pages = {}
    for u, pg in pages_meta.items():
        pub = pg.get('published') or pg.get('archive_date') or ''
        yr = page_year(pub)
        if yr and ref_year - yr > STALE_YEARS:
            stale_pages[u] = str(pub)[:10]
    for n in notes:
        if not n.get('published') and n['url'] in pages_meta and pages_meta[n['url']].get('published'):
            yr = page_year(pages_meta[n['url']]['published'])
            if yr and ref_year - yr > STALE_YEARS: stale_pages.setdefault(n['url'], str(pages_meta[n['url']]['published'])[:10])
    mc_res = None
    if minicheck or minicheck_scorer is not None:
        import verifier as V
        mc_res = V.verify_notes(notes, scorer=minicheck_scorer)
    sites = Counter(urlsplit(n['url']).hostname for n in notes)
    tags = {urlsplit(n['url']).hostname: source_tag(n['url'], n['label']) for n in notes}
    confirmed = cross_check(notes)
    res['unread'] = clean_unread(run.get('unread'))
    res['engine_health'] = clean_health(run.get('engine_health'))
    contradictions = find_contradictions(notes)
    checks = report_check(report, notes, run.get('question', '')) if report else []
    res.update(notes=len(notes), refused_notes=sum(1 for r in res['refused'] if r['file'] == 'dossier.jsonl'),
               kinds=dict(Counter(n['kind'] for n in notes)), labels=dict(Counter(n['label'] or 'none' for n in notes)),
               sites=dict(sites.most_common()), source_tags=tags, confirmed_by={f'n{k}': v for k, v in confirmed.items()},
               multi_source_notes=sum(1 for v in confirmed.values() if v), contradictions=contradictions, report_check=checks,
               snapshot_verified=bool(has_snapshots), stale_pages=stale_pages, minicheck=mc_res,
               dossier_version=run.get('dossier_version', 1),
               run={k: run.get(k) for k in ('dossier_version', 'exit_ip', 'status', 'profile', 'network', 'rounds', 'used_queries',
               'pages', 'notes', 'rejected_quotes', 'unsupported_notes', 'mbytes', 'model_calls', 'tokens', 'seconds', 'engines', 'engine_errors', 'blocked_hosts', 'timing', 'extras', 'pages_cleaned')})
    if out.exists(): shutil.rmtree(out)
    out.mkdir(parents=True)
    with open(out / 'dossier.jsonl', 'w') as f:
        for n in notes: f.write(json.dumps(n, ensure_ascii=False) + '\n')
    (out / 'report.md').write_text(safe_report(report))
    res['clean_sha256'] = {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in sorted(out.iterdir())}
    # Full text of the pages that passed, for the answer model on the host. Beside clean/, so it never reaches a builder VM.
    pt = ''.join(json.dumps(p, ensure_ascii=False) + '\n' for p in page_texts)
    (out.parent / 'page_texts.jsonl').write_text(pt)
    res['page_texts'] = dict(n=len(page_texts), sha256=hashlib.sha256(pt.encode()).hexdigest())
    (out.parent / 'gate.json').write_text(json.dumps(res, indent=1))     # reports sit beside clean/, in the job folder
    (out.parent / 'gate.md').write_text(render(res, notes, report))
    return res


def clean_unread(rows):
    """Results the scout found but did not read, for the answer model: only well-formed ones that pass the text checks."""
    out = []
    for u in rows if isinstance(rows, list) else []:
        if not isinstance(u, dict) or not all(isinstance(u.get(k), str) for k in ('title', 'url', 'kind', 'why')): continue
        if len(u['title']) > 200 or len(u['url']) > 300 or not re.match(r'https?://[^\s/]', u['url']): continue
        if u['why'] not in ('not opened', 'could not be loaded') or u['kind'] not in ('web', 'onion'): continue
        if text_problem(u['title']) or CTRL.search(u['url']) or blocked(u['title'] + ' ' + u['url'], u['url']): continue
        out.append({k: u[k] for k in ('title', 'url', 'kind', 'why')})
    return out[:10]


def clean_health(h):
    """Per-engine counters from the scout: the host's own engine names and counter names only, whole numbers 0..HEALTH_MAX.
    Anything else is dropped; no string from the VM is ever copied. Old runs have none."""
    out = {}
    for name in ENGINES if isinstance(h, dict) else []:
        c = h.get(name)
        got = {k: c[k] for k in HEALTH if type(c.get(k)) is int and 0 <= c[k] <= HEALTH_MAX} if isinstance(c, dict) else {}
        if got: out[name] = got
    return out


def health_line(h):
    """'engines: ahmia 2 ok, 1 timeout; searxng 4 ok' from clean_health() output; '' when there is nothing to say."""
    parts = [f'{n} ' + ', '.join(f'{v} {k}' for k, v in c.items() if v) for n, c in h.items() if any(c.values())]
    return 'engines: ' + '; '.join(parts) if parts else ''


def _defang_urls(t):
    t = re.sub(r'(?<![A-Za-z0-9])(https?)://', r'\1\\://', t, flags=re.I)
    return re.sub(r'(?<![A-Za-z0-9])www\.', r'www\\.', t, flags=re.I)


def safe(t):
    """Text from the web or untrusted VM, made inert for Markdown viewers and terminals: strips C0/C1/bidi controls,
    escapes images/HTML/link syntax, and breaks bare http(s):// and www. autolinks (clicking goes out from your real IP)."""
    t = RENDER_CTRL.sub('', str(t)).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
    t = re.sub(r'([!\[\]()`*_|])', r'\\\1', t)
    return _defang_urls(t)


def safe_report(text):
    """Qwen's Markdown report keeps headings, lists and bold; control chars, images, HTML, links and bare URLs are made inert."""
    t = RENDER_CTRL.sub('', str(text)).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
    t = re.sub(r'\\*!\[', r'!\\[', t)                  # handle escaped backslashes before ![
    t = re.sub(r'\\*\]\(', r'\\](', t)                 # handle [click\](https://evil) bypass
    t = re.sub(r'^(\s*(?:(?:&gt;|[-*+])\s+)*)\[([^\]]+)\]:\s*\S+', r'\1\\[\2]: ', t, flags=re.M)
    return _defang_urls(t)


def code(t): return '`' + RENDER_CTRL.sub('', str(t)).replace('`', "'") + '`'


def render(res, notes, report):
    r = res['run']; L = [f'# Gate report — {"OK" if res["ok"] else "PROBLEMS"}', '',
                         '> Web text below is shown as plain text. URLs are not links on purpose: opening one in a normal browser '
                         'goes out from your real IP; open .onion addresses only in Tor Browser.', '']
    L.append(f'- Run: {safe(r.get("status"))}, profile {safe(r.get("profile"))}, network {safe(r.get("network"))}{", exit IP " + code(r["exit_ip"]) if r.get("exit_ip") else ""}, {safe(r.get("rounds"))} round(s), '
             f'queries {safe(r.get("used_queries"))}, {safe(r.get("pages"))} pages, {safe(r.get("mbytes"))} MB, {safe(r.get("seconds"))} s, '
             f'{safe(r.get("model_calls"))} Qwen calls, tokens {safe(r.get("tokens"))}')
    L.append(f'- Notes kept: {res["notes"]} (kinds {safe(res["kinds"])}, labels {safe(res["labels"])}); refused by the gate: {res["refused_notes"]}; '
             f'quotes the scout rejected as not verbatim: {safe(r.get("rejected_quotes"))}; '
             f'notes dropped because the quote did not support the claim: {safe(r.get("unsupported_notes"))}')
    if isinstance(r.get('timing'), dict):
        tm = r['timing']
        L.append(f'- Time: Qwen {safe(tm.get("model_s"))} s, waiting for the network {safe(tm.get("net_wait_s"))} s, other {safe(tm.get("other_s"))} s; extras {safe(r.get("extras"))}; pages cleaned {safe(r.get("pages_cleaned"))}')
    if res.get('stale_pages'): L.append(f'- Stale pages (>{STALE_YEARS}y old): {len(res["stale_pages"])}')
    mc = res.get('minicheck')
    if isinstance(mc, dict):
        if mc.get('status') == 'ok':
            L.append(f'- Independent verifier (MiniCheck-FT5): {len(mc.get("flagged", []))} flagged below {mc.get("threshold")}')
        else:
            L.append(f'- Independent verifier (MiniCheck-FT5): {safe(mc.get("status"))} ({safe(mc.get("reason"))})')
    if res['notes']: L.append(f'- Facts confirmed by 2+ sites: {res["multi_source_notes"]} of {res["notes"]} notes (the rest are single-source)')
    if res.get('contradictions'): L.append(f'- Possible contradictions: {len(res["contradictions"])} pair(s) (see below)')
    if res['report_check']: L.append(f'- Report check: {len(res["report_check"])} sentence(s) to look at (see below)')
    if r.get('engine_errors') or r.get('blocked_hosts'): L.append(f'- Engine errors: {safe(r.get("engine_errors"))}; blocked sites: {safe(r.get("blocked_hosts"))}')
    if health_line(res['engine_health']): L.append('- ' + health_line(res['engine_health']))
    if res['unexpected']: L.append(f'- Unexpected files (refused): {safe(res["unexpected"])}')
    L += ['', '## Sources', ''] + [f'- {code(h)} [{safe(res["source_tags"].get(h, "unknown"))}]: {c} note(s)' for h, c in res['sites'].items()]
    if res['refused']: L += ['', '## Refused', ''] + [f'- {safe(x["file"])}{":" + str(x["line"]) if "line" in x else ""}: {safe(x["why"])}' for x in res['refused'][:100]]
    cb = res['confirmed_by']
    stale = res.get('stale_pages') or {}
    mc_flagged = set((res.get('minicheck') or {}).get('flagged') or [])
    mc_scores = (res.get('minicheck') or {}).get('scores') or {}
    def conf(n): return f' ✓ also {len(cb[f"n{n["id"]}"])} other site(s)' if cb.get(f'n{n["id"]}') else ' (single source)'
    def old(n): return f' [old: {safe(stale[n["url"]])}]' if n['url'] in stale else ''
    def mcf(n):
        nid = f'n{n["id"]}'
        return f' [verifier-flag: {mc_scores.get(nid, 0):.2f}]' if nid in mc_flagged else ''
    def tr(n): return f'\n  *(EN translation: {safe(n["translation"])})*' if n.get('translation') else ''
    L += ['', '## Notes', ''] + [f'- **n{n["id"]}** ({safe(n["kind"])}{", " + safe(n["label"]) if n["label"] else ""}; {safe(res["source_tags"].get(urlsplit(n["url"]).hostname, "unknown"))}{conf(n)}{old(n)}{mcf(n)}) {safe(n["claim"])}\n  > {safe(n["quote"][:400])}{tr(n)}\n  — {code(n["url"])}' for n in notes]
    if res.get('contradictions'):
        L += ['', '## Possible contradictions (check both sides)', ''] + [
            f'- {", ".join(safe(x) for x in c["notes"])} ({", ".join(code(s) for s in c["sites"])}): {safe(c["claims"][0])} **vs** {safe(c["claims"][1])}'
            for c in res['contradictions'][:20]]
    if res['report_check']:
        L += ['', '## Report check (sentences to look at)', ''] + [f'- {safe(x["why"])}{": " + ", ".join(safe(t) for t in x.get("terms", [])) if x.get("terms") else ""} — {safe(x["sentence"])}' for x in res['report_check'][:50]]
    L += ['', '## Scout report (citations checked)', '', safe_report(report)]
    return '\n'.join(L) + '\n'


if __name__ == '__main__':
    use_mc = '--minicheck' in sys.argv[2:]
    r = gate(sys.argv[1], minicheck=use_mc)
    print(json.dumps({k: r[k] for k in ('ok', 'notes', 'refused_notes', 'kinds', 'sites')}, indent=1))
