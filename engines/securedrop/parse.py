"""Official SecureDrop Directory JSON API (FPF).
The JSON array is fetched once with NO query string sent (privacy) and filtered locally against the query.
Matches trigger when the query asks about SecureDrop/whistleblowing/journalism/onion services, or names an outlet
in the directory (e.g. "Guardian", "ProPublica"). Returned onion addresses are marked label='verified'."""
import json, re

TOPICAL = {'securedrop', 'whistleblow', 'whistleblower', 'whistleblowing', 'journalis', 'journalist',
           'journalists', 'journalism', 'newsroom', 'newsrooms', 'source', 'sources', 'leaks', 'leak',
           'tips', 'submit', 'press', 'reporter', 'reporters', 'media', 'onion'}
STOP = {'which', 'what', 'that', 'this', 'with', 'from', 'have', 'does', 'their', 'about', 'into', 'how',
        'can', 'and', 'the', 'for', 'are', 'who', 'run', 'runs', 'offer', 'use', 'used', 'using', 'safely'}
V3_RE = re.compile(r'^[a-z2-7]{56}\.onion$', re.I)

def _tokens(q):
    return [w for w in re.findall(r'[a-z0-9]{3,}', (q or '').lower()) if w not in STOP]

def parse(page, cfg, query=''):
    try: data = json.loads(page)
    except ValueError: return []
    if not isinstance(data, list): return []
    toks = _tokens(query)
    if not toks: return []
    broad = any(t in TOPICAL or t.startswith(('whistleblow', 'journalis', 'securedrop')) for t in toks)
    out = []
    for item in data:
        if not isinstance(item, dict): continue
        addr = str(item.get('onion_address') or '').strip().lower()
        host = addr.split('://', 1)[-1].split('/', 1)[0]
        if not V3_RE.fullmatch(host): continue
        url = addr if addr.startswith(('http://', 'https://')) else f'http://{host}/'
        title = str(item.get('title') or '').strip()
        oname = str(item.get('onion_name') or '').strip()
        landing = str(item.get('landing_page_url') or '').strip()
        desc = str(item.get('description') or '').strip()
        hay = f'{title} {oname} {landing} {desc} {host}'.lower()
        hits = sum(1 for t in toks if t in hay)
        if not hits and not broad: continue
        if not hits and len(toks) == 1 and toks[0] in ('securedrop', 'onion'): hits = 1
        elif not hits: continue
        snip_parts = [p for p in [
            f'Official SecureDrop instance ({oname})' if oname else 'Official SecureDrop instance',
            f'Landing: {landing}' if landing else '',
            desc,
        ] if p]
        out.append((hits, {'title': f'{title} | SecureDrop' if title else host, 'url': url,
                           'snippet': ' — '.join(snip_parts)[:600], 'label': 'verified'}))
    out.sort(key=lambda z: -z[0])
    return [r for _, r in out]
