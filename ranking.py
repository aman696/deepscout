"""Search results before anything is opened: canonical URLs, source tiers (sources.toml), dedupe, topic match, first ranking."""
import re
from urllib.parse import parse_qsl, urlencode, urlsplit

from stoplist import SOURCES

STOP = {'which', 'what', 'that', 'this', 'with', 'from', 'they', 'them', 'have', 'does', 'other', 'someone', 'check', 'there', 'their', 'about', 'into', 'how', 'can', 'and', 'the', 'reach', 'safely', 'countries', 'readers'}
# Words that say where to look, not what about; "onion" alone must not make a SecureDrop entry look relevant.
GENERIC = STOP | {'the', 'and', 'for', 'onion', 'onions', 'tor', 'dark', 'deep', 'web', 'darkweb', 'darknet', 'site', 'sites', 'website',
                  'websites', 'page', 'pages', 'link', 'links', 'official', 'http', 'https', 'www', 'com', 'org', 'search', 'find'}
TRACKING_PARAMS = {'utm_source', 'utm_medium', 'utm_campaign', 'utm_term', 'utm_content', 'fbclid', 'gclid', 'mc_cid', 'mc_eid', 'ref', 'ref_src', 'igsh'}
TIER_BOOST = {'official': 1.5, 'ngo': 1.2, 'project': 1.2, 'outlet': 1.0, 'onion, verified': 1.3, 'blog/forum': -1.0, 'onion': 0.0, 'unknown': 0.0}
SHORT_ONION = re.compile(r'https?://([a-z2-7]{4,})\.{3,}([a-z2-7]{4,})\.onion')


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
