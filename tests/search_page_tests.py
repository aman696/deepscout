"""Getting one page: redirects, prefetch, cookies, Tor rules, mirrors, Onion-Location, Wayback, PDF."""
import json

from search_base import ENG, ENG_ALL, FakeQwen, WEB_PAGE, check, scout_fetch, tmp       # puts the sources on sys.path
import scout as S


def run():
    # redirect: an engine's click-through link resolves to the real address
    REAL = 'http://sdolvtfhatvsysc6l34d65ymdwxcujausv7k5jk4cy5ttzhjoi6fzvyd.onion/'
    def redir(url, t): return (WEB_PAGE, 'text/html', len(WEB_PAGE), REAL if '/out/' in url else url)
    sr = S.Scout({'question': 'q', 'profile': 'short', 'network': 'tor'}, tmp / 'wide1', chat=FakeQwen(), fetcher=redir, engines=ENG_ALL); sr.round = 1
    got = sr.load(dict(url='http://2fd6cemt4gmccflhm6imvdfvli3nf7zn6rfrwpsy7uhxrgbypvwf5fad.onion/out/eyJA', title='t', snippet='', kind='onion', label='', engine='excavator', marked=False))
    check('scout: follows an engine redirect and records the real address', got and got[0]['url'] == REAL and any(e['kind'] == 'redirected' for e in sr.events), got and got[0]['url'])
    sr.blocked_hosts.add('blockedsite.example')
    got = (lambda: sr.load(dict(url='http://2fd6cemt4gmccflhm6imvdfvli3nf7zn6rfrwpsy7uhxrgbypvwf5fad.onion/out/X2', title='t', snippet='', kind='onion', label='', engine='excavator', marked=False)))
    sr.fetch_raw = lambda u, t: (WEB_PAGE, 'text/html', len(WEB_PAGE), 'http://blockedsite.example/')
    check('scout: a redirect to a blocked site is refused', got() is None)

    # prefetch: pages download in parallel ahead of reading; timing split model vs network
    import time as _t2
    def slow_pages(url, timeout):
        _t2.sleep(0.3); return scout_fetch(url, timeout)
    spf = S.Scout({'question': 'Which news organisations run SecureDrop onion services?', 'profile': 'short', 'network': 'tor'}, tmp / 'pf1', chat=FakeQwen(), fetcher=slow_pages, engines=ENG)
    spf.round = 1
    cands = [dict(url=f'https://securedrop.org/p{i}', title='t', snippet='', kind='web', label='', engine='x', marked=False) for i in range(3)]
    t0 = _t2.monotonic(); spf.prefetch([c['url'] for c in cands]); got = [spf.load(c) for c in cands]; took = _t2.monotonic() - t0
    check('prefetch: 3 pages downloaded in parallel (0.3 s each, about 0.3 s total instead of 0.9 s)', took < 0.75 and all(got), round(took, 2))
    check('prefetch: waiting time is counted as network time', spf.timing['net_wait_s'] > 0.2, spf.timing)
    spf.write('# r', 'complete'); rj = json.loads((tmp / 'pf1' / 'run.json').read_text())
    check('run.json: timing (model / network / other) and extras status recorded', set(rj['timing']) == {'model_s', 'net_wait_s', 'other_s'} and rj['extras'] == {'extras': 'not imported'}, (rj['timing'], rj['extras']))

    # cookies: only for engines that opt in, only on their own host
    import urllib.request as _ur
    ck = S.Scout({'question': 'q', 'profile': 'short', 'network': 'tor'}, tmp / 'wide5', chat=FakeQwen(), fetcher=scout_fetch, engines=ENG_ALL).cookies
    pol = ck._policy
    def ok_for(url): return not pol.is_not_allowed(_ur.urlparse(url).hostname)
    check('cookies: kept only for Excavator (opted in), on its own host', ok_for('http://2fd6cemt4gmccflhm6imvdfvli3nf7zn6rfrwpsy7uhxrgbypvwf5fad.onion/out/x') and not ok_for('http://tor66sewebgixwhcqfnp5inzp5x5uohhdy3kvtnyfxc2e5mxiuh34iid.onion/') and not ok_for('https://securedrop.org/'))
    ck2 = S.Scout({'question': 'q', 'profile': 'short', 'network': 'tor'}, tmp / 'wide6', chat=FakeQwen(), fetcher=scout_fetch, engines=ENG).cookies._policy
    check('cookies: none at all when no engine opts in', ck2.is_not_allowed('securedrop.org') and ck2.is_not_allowed('2fd6cemt4gmccflhm6imvdfvli3nf7zn6rfrwpsy7uhxrgbypvwf5fad.onion'))

    # Tor: clear-web http is upgraded, https->http redirects refused
    seen = []
    def rec(url, t):
        seen.append(url); return WEB_PAGE, 'text/html', len(WEB_PAGE)
    st_ = S.Scout({'question': 'q', 'profile': 'short', 'network': 'tor'}, tmp / 'audit1', chat=FakeQwen(), fetcher=rec, engines=ENG); st_.round = 1
    st_.load(dict(url='http://plain.example.org/a', title='t', snippet='', kind='web', label='', engine='x', marked=False))
    check('audit: in Tor mode clear-web http is fetched as https first', seen == ['https://plain.example.org/a'], seen)
    sw = S.Scout({'question': 'q', 'profile': 'short', 'network': 'warp'}, tmp / 'audit2', chat=FakeQwen(), fetcher=rec, engines=ENG); sw.round = 1; seen.clear()
    sw.load(dict(url='http://plain.example.org/b', title='t', snippet='', kind='web', label='', engine='x', marked=False))
    check('audit: WARP mode leaves http as it is', seen == ['http://plain.example.org/b'], seen)
    import urllib.request as _u, urllib.error as _ue
    nd = S.NoDowngrade()
    try: nd.redirect_request(_u.Request('https://a.example/'), None, 302, 'Found', {}, 'http://a.example/'); down = 'allowed'
    except _ue.HTTPError: down = 'refused'
    check('audit: https -> http redirect refused', down == 'refused')
    check('audit: https -> https redirect still followed', nd.redirect_request(_u.Request('https://a.example/'), None, 302, 'Found', {}, 'https://b.example/') is not None)

    # 7. SimHash mirror/clone collapse & Onion-Location capture & full-page blocked()
    t_a = ' '.join(f'Sentence {i} discusses investigative journalism standards, cryptographic verification of onion services, metadata minimization, whistleblower protections, and independent archival practices.' for i in range(25))
    t_b = t_a + ' Minor footer difference.'
    check('simhash: near-duplicate pages have tiny Hamming distance',
          S.hamming(S.simhash64(t_a), S.simhash64(t_b)) <= 6, S.hamming(S.simhash64(t_a), S.simhash64(t_b)))
    check('onion-location: accepts valid v3 onion URL and rejects clear-web/v2',
          S.parse_onion_location('http://sdolvtfhatvsysc6l34d65ymdwxcujausv7k5jk4cy5ttzhjoi6fzvyd.onion/dir/') is not None
          and S.parse_onion_location('https://evil.example/') is None
          and S.parse_onion_location('http://short.onion/') is None)
    sc_mir = S.Scout({'question': 'q', 'profile': 'short', 'network': 'tor'}, tmp / 'run-mir', chat=FakeQwen(),
                     fetcher=lambda u, t: (f'<html><head><title>Mirror</title><meta http-equiv="onion-location" content="http://sdolvtfhatvsysc6l34d65ymdwxcujausv7k5jk4cy5ttzhjoi6fzvyd.onion/"></head><body><p>{t_a}</p></body></html>', 'text/html', 1500),
                     engines=ENG)
    got1 = sc_mir.load({'url': 'https://a.org/1', 'title': 'A', 'kind': 'web', 'label': '', 'engine': 'searxng'})
    got2 = sc_mir.load({'url': 'http://sdolvtfhatvsysc6l34d65ymdwxcujausv7k5jk4cy5ttzhjoi6fzvyd.onion/1', 'title': 'M', 'kind': 'onion', 'label': '', 'engine': 'ahmia'})
    check('mirror: cloned page on another domain is skipped and onion-location is captured',
          got1 is not None and got1[0]['onion_location'].endswith('.onion/') and got2 is None and sc_mir.mirrors_skipped == 1,
          (bool(got1), bool(got2), sc_mir.mirrors_skipped))
    # Full-page blocked() scan beyond 20,000 chars
    sc_blk = S.Scout({'question': 'q', 'profile': 'plain', 'network': 'warp'}, tmp / 'run-blk', chat=FakeQwen(),
                     fetcher=lambda u, t: ('<html><body>' + ('safe text ' * 2500) + ' free child porn here</body></html>', 'text/html', 30000),
                     engines=ENG)
    check('safety: blocked() scans past 20,000 chars of page body',
          sc_blk.load({'url': 'https://late.org/x', 'title': 'Late', 'kind': 'web', 'label': '', 'engine': 'searxng'}) is None
          and 'late.org' in sc_blk.blocked_hosts)

    check('onion-location: clear-web Onion-Location header/meta is queued as verified onion candidate',
          any(d['url'].endswith('.onion/') and d['label'] == 'verified' for d in getattr(sc_mir, 'discovered_onions', [])),
          getattr(sc_mir, 'discovered_onions', []))

    # 11. Wayback CDX archive fallback for Tor-blocked/dead clear-web pages (never for .onion)
    wb_calls = []
    def wb_fetch(u, t):
        wb_calls.append(u)
        if u == 'https://amnesty.example/report': raise OSError('HTTP 403')
        if 'web.archive.org/cdx/search/cdx' in u:
            return json.dumps([['timestamp', 'original'], ['20261115123456', 'https://amnesty.example/report']]), 'application/json', 100
        if u == 'https://web.archive.org/web/20261115123456id_/https://amnesty.example/report':
            return WEB_PAGE, 'text/html', len(WEB_PAGE)
        raise OSError('offline')
    sc_wb = S.Scout({'question': 'q', 'profile': 'short', 'network': 'tor'}, tmp / 'run-wb', chat=FakeQwen(), fetcher=wb_fetch, engines=ENG)
    got_wb = sc_wb.load({'url': 'https://amnesty.example/report', 'title': 'Amnesty', 'kind': 'web', 'label': '', 'engine': 'searxng'})
    got_on = sc_wb.load({'url': 'http://sdolvtfhatvsysc6l34d65ymdwxcujausv7k5jk4cy5ttzhjoi6fzvyd.onion/', 'title': 'O', 'kind': 'onion', 'label': '', 'engine': 'ahmia'})
    check('wayback: blocked clear-web page falls back to raw CDX snapshot dated 2026-11-15; .onion never sent to Wayback',
          got_wb is not None and got_wb[0]['archive_date'] == '2026-11-15' and got_wb[0]['title'].startswith('[Archived 2026-11-15]')
          and sc_wb.archived_pages == 1 and got_on is None
          and not any('sdolvtfhat' in u and 'archive.org' in u for u in wb_calls), (wb_calls, sc_wb.archived_pages))

    # 15. pypdfium2 extract_pdf helper & deps.lock format check
    class _FakeTP:
        def __init__(self, t): self.t = t
        def get_text_range(self): return self.t
        def close(self): pass
    class _FakePage:
        def __init__(self, t): self.t = t
        def get_textpage(self): return _FakeTP(self.t)
        def close(self): pass
    class _FakePDF:
        def __init__(self, data): self.pages = [_FakePage('Page one facts.'), _FakePage('Page two details.')]
        def __len__(self): return len(self.pages)
        def __getitem__(self, i): return self.pages[i]
        def close(self): pass
    class _FakePdfMod:
        PdfDocument = _FakePDF
    ex_pdf = S.X.Extras.__new__(S.X.Extras); ex_pdf.pdf = _FakePdfMod()
    check('pdf: extract_pdf reads pages cleanly and respects max_pages cap',
          ex_pdf.extract_pdf(b'%PDF-1.4') == 'Page one facts.\n\nPage two details.'
          and ex_pdf.extract_pdf(b'%PDF-1.4', max_pages=1) == 'Page one facts.')
