"""What the accepted notes are worth: source tags, confirmation by other sites, contradictions, report check, stale pages."""
import re, time, tomllib
from pathlib import Path
from urllib.parse import urlsplit

_SRC = Path(__file__).resolve().parent / 'sources.toml'
SOURCES = tomllib.loads(_SRC.read_text()) if _SRC.exists() else {}
WORD = re.compile(r'[a-z0-9]{4,}')
STOPW = {'that', 'this', 'with', 'from', 'they', 'their', 'have', 'been', 'which', 'what', 'when', 'were', 'will', 'also',
         'into', 'than', 'such', 'some', 'more', 'most', 'other', 'these', 'those', 'about', 'there', 'where', 'while', 'does',
         'used', 'using', 'uses', 'page', 'site', 'states', 'says', 'said', 'according', 'only', 'very', 'many', 'each'}
NAME = re.compile(r"(?<![\w-])([A-Z][A-Za-z0-9&'.-]{2,}|\d[\d,.]*\d|\d)")
NEG_RE = re.compile(r"\b(not|never|no|none|cannot|can't|doesn't|don't|didn't|won't|isn't|aren't|wasn't|weren't|without|unavailable|forbidden)\b", re.I)
STALE_YEARS = 2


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


def page_year(date_str):
    m = re.match(r'^(\d{4})', str(date_str or '').strip())
    return int(m.group(1)) if m else None


def find_stale(notes, pages_meta):
    """{url: date} of the pages whose own date is more than STALE_YEARS old."""
    ref_year = time.gmtime().tm_year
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
    return stale_pages
