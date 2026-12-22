"""HTML reader (minidom) and engine plug-ins: loading, refusals, parsers on saved result pages."""
import calendar, json, shutil

from search_base import DANEX_FX, ENG, ENG_ALL, FX, FXP, SD_API_FX, SX, TORGOL_FX, check, errs, pages, tmp       # puts the sources on sys.path
import engines as E
import minidom


def run():
    # ------------------------------------------------------------------ minidom
    d = minidom.parse('<html><head><title>T</title><script>evil()</script></head><body><div class="a b"><p>Hello <b>world</b></p>'
                      '<style>x{}</style><ul><li>one<li>two</ul></div><img src=x><p>broken')
    check('minidom: title', d.find('title').text() == 'T')
    check('minidom: scripts and styles never in text', 'evil' not in d.text() and 'x{}' not in d.text(), d.text())
    check('minidom: class lookup', d.find('div', cls='b') is not None)
    check('minidom: block text keeps lines', d.find('body').text('\n').splitlines()[:3] == ['Hello world', 'one', 'two'], d.find('body').text('\n'))
    check('minidom: broken HTML tolerated', 'broken' in d.text())

    # ------------------------------------------------------------------ engines

    check('engines: all ten shipped plug-ins load', set(ENG_ALL) == {'searxng', 'wikipedia', 'ahmia', 'vormweb', 'tor66', 'onionland', 'excavator', 'danex', 'torgol', 'securedrop'} and not errs, (set(ENG_ALL), errs))

    check('engines: kinds', ENG['searxng'].kind == 'web' and ENG['ahmia'].kind == ENG['vormweb'].kind == 'onion')
    check('engines: onion engines only in Tor mode', not ENG['ahmia'].usable('warp') and ENG['ahmia'].usable('tor'))
    check('engines: the SearXNG service works in both modes', ENG['searxng'].usable('warp') and ENG['searxng'].usable('tor'))

    def bad_engine(name, toml, parse='def parse(p, c): return []\n'):
        d = tmp / 'eng' / name; shutil.rmtree(d, ignore_errors=True); d.mkdir(parents=True)
        (d / 'engine.toml').write_text(toml); (d / 'parse.py').write_text(parse)
        try: E.Engine(d); return None
        except E.EngineError as e: return str(e)
    good_toml = 'name = "x"\nkind = "web"\nnetwork = "warp"\nsearch_url = "https://e.org/s?q={q}"\n'
    check('engines: a minimal new plug-in loads (adding an engine = adding a folder)', bad_engine('x', good_toml) is None)
    for label, toml, want in [('unknown key', good_toml + 'run = "rm"\n', 'unknown'), ('no {q}', good_toml.replace('{q}', 'x'), 'search_url'),
                              ('ftp URL', good_toml.replace('https', 'ftp'), 'search_url'), ('bad kind', good_toml.replace('"web"', '"all"'), 'kind'),
                              ('bad network', good_toml.replace('"warp"', '"direct"'), 'network'), ('bad label', good_toml + 'skip_labels = ["evil"]\n', 'labels')]:
        check(f'engines: refuses {label}', want in (bad_engine('x', toml) or ''), bad_engine('x', toml))
    check('engines: name must match the folder', 'folder' in (bad_engine('y', good_toml) or ''))
    check('engines: parse.py without parse() refused', 'parse()' in (bad_engine('x', good_toml, 'x = 1\n') or ''))

    seen_urls = []
    def fx_fetch(url):
        seen_urls.append(url)
        if 'search/?q=' in url: return pages['ahmia']
        if url.endswith('.onion/'): return pages['ahmia-home']
        if 'vormweb' in url: return pages['vorm']
        raise AssertionError(url)
    r = ENG['ahmia'].search(fx_fetch, 'secure drop')
    check('ahmia: one-time form token fetched and sent', any('9b3eb8=809206' in u and 'q=secure+drop' in u for u in seen_urls), seen_urls)
    check('ahmia: results parsed to onion URLs', len(r) == 3 and all(x['url'].startswith('http://') and '.onion' in x['url'] for x in r), r)
    r = ENG['vormweb'].search(fx_fetch, 'securedrop')
    check('vormweb: verified labels parsed', len(r) == 3 and all(x['label'] == 'verified' for x in r), [x['label'] for x in r])
    risky = pages['vorm'].replace('verified-badge-black.png', 'risky-badge-colored.png', 1).replace('verified-badge-black.png', 'warning-badge-colored.png', 1)
    pages['vorm'] = risky
    r = ENG['vormweb'].search(fx_fetch, 'securedrop')
    check('vormweb: "risky" results dropped, "warning" kept but marked', len(r) == 2 and r[0]['label'] == 'warning' and r[0]['marked'] and not r[1]['marked'], r)
    sx = json.dumps({'results': [{'title': 'A', 'url': 'https://a.org/x', 'content': 'c'}, {'title': 'J', 'url': 'javascript:alert(1)'},
                                 {'title': 'F', 'url': 'file:///etc/passwd'}, {'title': 'A again', 'url': 'https://a.org/x'}]})
    r = ENG['searxng'].search(lambda u: sx, 'q')
    check('engines: non-http(s) and duplicate URLs dropped', [x['url'] for x in r] == ['https://a.org/x'], r)

    # ------------------------------------------------------------------ wider onion search (2026-12-19)
    check('engines: filtered flag (Ahmia, VormWeb, SecureDrop filter; others do not)',
          {n: e.cfg['filtered'] for n, e in ENG_ALL.items() if e.kind == 'onion'} == {'ahmia': True, 'vormweb': True, 'tor66': False, 'onionland': False, 'excavator': False, 'danex': False, 'torgol': False, 'securedrop': True})
    check('engines: all eight onion engines need Tor mode', all(not e.usable('warp') and e.usable('tor') for e in ENG_ALL.values() if e.kind == 'onion'))

    sd_seen = []
    def sd_fetch(u): sd_seen.append(u); return SD_API_FX
    r_sd = ENG_ALL['securedrop'].search(sd_fetch, 'Guardian SecureDrop')
    r_sd2 = ENG_ALL['securedrop'].search(sd_fetch, 'ProPublica')
    check('securedrop: static JSON fetched once with no query leak, cached, filtered locally, marked verified',
          sd_seen == ['https://securedrop.org/api/v1/directory/']
          and len(r_sd) == 2 and r_sd[0]['title'] == 'The Guardian | SecureDrop' and r_sd[0]['label'] == 'verified'
          and len(r_sd2) == 1 and r_sd2[0]['title'] == 'ProPublica | SecureDrop', (sd_seen, r_sd, r_sd2))

    r_dx = ENG_ALL['danex'].search(lambda u: DANEX_FX, 'securedrop')
    check('danex: skips hidden survey banner, unwraps /redir URL directly, keeps snippets',
          [x['url'] for x in r_dx] == ['http://cy6wj77vryhcyh6go576hxycjz4wxlo4s5vevdinkw3armwzty5jozyd.onion', 'http://sdolvtfhatvsysc6l34d65ymdwxcujausv7k5jk4cy5ttzhjoi6fzvyd.onion/directory/']
          and '2600' in r_dx[0]['snippet'] and 'directory' in r_dx[1]['snippet'].lower(), r_dx)
    r_tg = ENG_ALL['torgol'].search(lambda u: TORGOL_FX, 'securedrop')
    check('torgol: parses result-card titles, URLs and snippets',
          len(r_tg) == 2 and 'fpfjxcrmw' in r_tg[0]['url'] and 'whistleblowers' in r_tg[0]['snippet'], r_tg)

    r = ENG_ALL['tor66'].search(lambda u: FXP['tor66'], 'securedrop')
    check('tor66: results parsed, links to Tor66 itself skipped', [x['title'] for x in r] == ['Welcome | DR | SecureDrop', 'Welcome | ProPublica | SecureDrop'], r)
    r = ENG_ALL['onionland'].search(lambda u: FXP['onionland'], 'securedrop')
    check('onionland: ads skipped, real addresses taken from div.link', [x['url'] for x in r] == ['http://xp44cagis447k3lpb4wwhcqukix6cgqokbuys24vmxmbzmaq2gjvc2yd.onion/', 'http://sdolvtfhatvsysc6l34d65ymdwxcujausv7k5jk4cy5ttzhjoi6fzvyd.onion/'], r)
    r = ENG_ALL['excavator'].search(lambda u: FXP['excavator'], 'securedrop')
    check('excavator: ads skipped, click-through links kept, shortened address in the snippet', len(r) == 2 and all('/out/' in x['url'] for x in r) and 'sdolvtfhatvs........i6fzvyd.onion' in r[0]['snippet'], r)
    seen_q = []
    ENG_ALL['excavator'].search(lambda u: seen_q.append(u) or FXP['excavator'], 'secure drop')
    check('excavator: query sent as ?query=', seen_q and seen_q[0].endswith('/search?query=secure+drop'), seen_q)

    # Ahmia: results not seen alive within max_age_days (7) are dropped
    _ah = (FX / 'ahmia-results.html').read_text(); _ahh = (FX / 'ahmia-home.html').read_text()
    def _ahf(u): return _ah if 'search' in u else _ahh
    E.NOW = calendar.timegm((2026, 12, 19, 0, 0, 0)); fresh = ENG_ALL['ahmia'].search(_ahf, 'x')
    E.NOW = calendar.timegm((2027, 2, 1, 0, 0, 0)); stale = ENG_ALL['ahmia'].search(_ahf, 'x')
    E.NOW = calendar.timegm((2026, 12, 2, 0, 0, 0)); allr = ENG_ALL['ahmia'].search(_ahf, 'x')
    check('ahmia: results last seen over 7 days ago are dropped', (len(allr), len(fresh), len(stale)) == (3, 1, 0), (len(allr), len(fresh), len(stale)))
    check('ahmia: last-seen dates parsed (and junk ignored)', ENG_ALL['ahmia'].mod.when('Dec. 16, 2026, 1:33 p.m.') == calendar.timegm((2026, 12, 16, 0, 0, 0)) and ENG_ALL['ahmia'].mod.when('soon') is None)

    # ------------------------------------------------------------------ search-engine upgrades (2026-12-19)
    # 1. minidom inline boundary spacing
    md_sp = minidom.parse('<p><a href="/a">Guardian SecureDrop page</a><a href="/b">About us</a>, read <b>more</b>.</p>')
    check('minidom: keeps space between adjacent inline tags without breaking punctuation',
          md_sp.text() == 'Guardian SecureDrop page About us, read more.', md_sp.text())

    # 2. SearXNG params validation & passthrough
    seen_sx = []
    ENG_ALL['searxng'].search(lambda u: seen_sx.append(u) or SX, 'press freedom',
                              params={'categories': 'news', 'language': 'en', 'pageno': 2, 'time_range': 'year', 'evil': '1'})
    check('engines: SearXNG forwards allowed params only (categories, language, pageno, time_range)',
          seen_sx and 'categories=news' in seen_sx[0] and 'language=en' in seen_sx[0] and 'pageno=2' in seen_sx[0]
          and 'time_range=year' in seen_sx[0] and 'evil=' not in seen_sx[0], seen_sx)
    seen_vw = []
    ENG_ALL['vormweb'].search(lambda u: seen_vw.append(u) or pages['vorm'], 'securedrop', params={'categories': 'news', 'pageno': 2})
    check('engines: engines without supports_params ignore optional params',
          seen_vw and 'categories=' not in seen_vw[0] and 'pageno=' not in seen_vw[0], seen_vw)
    check('engines: refuses unknown supports_params entry',
          'supports_params' in (bad_engine('x', good_toml + 'supports_params = ["api_key"]\n') or ''))

    # 3. Tor66 snippet extraction (without bleeding into next result)
    t66_html = ('<div><b><a href="http://aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.onion/">Alpha</a></b>'
                ' Alpha info http://aaaa.onion/ Independent whistleblower news service for journalists.<br>'
                '<b><a href="http://bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb.onion/">Beta</a></b>'
                ' Beta info http://bbbb.onion/ Privacy email documentation mirror page.</div>')
    t66_res = ENG_ALL['tor66'].search(lambda u: t66_html, 'test')
    check('tor66: extracts snippet without bleeding into next result',
          len(t66_res) == 2 and 'whistleblower' in t66_res[0]['snippet'] and 'Privacy email' not in t66_res[0]['snippet']
          and 'Privacy email' in t66_res[1]['snippet'], t66_res)

    check('engines: wikipedia JSON API works in both modes when enabled and strips highlight spans',
          not ENG_ALL['wikipedia'].cfg['enabled']
          and ENG_ALL['wikipedia'].search(lambda u: json.dumps({'query': {'search': [{'title': 'SecureDrop', 'snippet': '<span class="searchmatch">SecureDrop</span> whistleblower platform'}]}}), 'SecureDrop')[0]['snippet'] == 'SecureDrop whistleblower platform')
