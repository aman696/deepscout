"""Many engines and many results: parallel search, health, reranking, consensus, passages, page 2."""
import json

from search_base import DANEX_FX, ENG, ENG_ALL, FX, FXP, FakeQwen, LONG_HTML, SD_API_FX, TORGOL_FX, check, scout_fetch, secret_fact, tmp       # puts the sources on sys.path
import scout as S
import minidom


def run():
    # parallel engine search: all onion engines at once, results merged in engine order
    import time as _time, threading as _th
    PFX = {'juhanurmih': None, 'vormweb.de': (FX / 'vormweb-results.html').read_text(), 'tor66sewe': FXP['tor66'],
           '3bbad7fau': FXP['onionland'], '2fd6cemt4': FXP['excavator'], 'danexio62': DANEX_FX, 'torgolnpe': TORGOL_FX, 'securedrop.org': SD_API_FX}
    AH_HOME, AH_RES = (FX / 'ahmia-home.html').read_text(), (FX / 'ahmia-results.html').read_text()
    live = {'now': 0, 'max': 0}; lk = _th.Lock(); sizes = []
    def slow_fetch(url, timeout):
        with lk: live['now'] += 1; live['max'] = max(live['max'], live['now'])
        _time.sleep(0.4)
        with lk: live['now'] -= 1
        if 'juhanurmih' in url: page = AH_RES if '/search/' in url else AH_HOME
        else: page = next(v for k, v in PFX.items() if k in url)
        with lk: sizes.append(len(page))
        return page, 'text/html', len(page)
    ENG_ALL['securedrop']._static_cache = None
    sp_ = S.Scout({'question': 'q', 'profile': 'deep', 'network': 'tor'}, tmp / 'par1', chat=FakeQwen(), fetcher=slow_fetch, engines=ENG_ALL); sp_.round = 1
    t0 = _time.monotonic(); res = sp_.search('onion', 'securedrop'); took = _time.monotonic() - t0
    order = [s_['engine'] for s_ in sp_.searches]
    check('parallel: 8 onion engines searched at the same time (9 fetches x 0.4 s would take 3.6 s one by one)', took < 1.3 and live['max'] >= 5, (round(took, 2), live))
    check('parallel: searches logged and merged in engine order, not arrival order', order == [n for n, e in ENG_ALL.items() if e.kind == 'onion'] and res and res[0]['engine'] == order[0], order)
    check('parallel: every engine returned results', all(s_['n'] > 0 and s_['error'] is None for s_ in sp_.searches), [(s_['engine'], s_['n'], s_['error']) for s_ in sp_.searches])
    check('parallel: byte counter adds up across threads', sp_.bytes == sum(sizes) and len(sizes) == 9, (sp_.bytes, sum(sizes), len(sizes)))
    def fail_one(url, timeout):
        if 'tor66sewe' in url: raise OSError('engine down')
        return slow_fetch(url, timeout)
    sp2 = S.Scout({'question': 'q', 'profile': 'deep', 'network': 'tor'}, tmp / 'par2', chat=FakeQwen(), fetcher=fail_one, engines=ENG_ALL); sp2.round = 1
    r2 = sp2.search('onion', 'securedrop')
    check('parallel: one engine failing does not stop the others', r2 and [s_['engine'] for s_ in sp2.searches if s_['error']] == ['tor66'], [(s_['engine'], s_['error']) for s_ in sp2.searches])

    # reranker and cleaner hooks (fake objects: the real ones run only inside the scout VM)
    class FakeRR:
        def score(self, q, texts): return [10.0 if 'best' in t else 9.0 if 'good' in t else 0.0 for t in texts]
    class FakeExtras:
        rr = FakeRR(); status = {'extras': 'fake'}; trafilatura = True
        def clean(self, html, url=None): return 'MAIN TEXT ' + 'Sources should use Tor Browser to reach the SecureDrop instance. ' * 6
    sx = S.Scout({'question': 'q', 'profile': 'short', 'network': 'warp'}, tmp / 'rr1', chat=FakeQwen(), fetcher=scout_fetch, engines=ENG, extras=FakeExtras())
    cs = [dict(url=f'https://a.example/{i}', title=f'title {i}', snippet='best' if i == 3 else 'meh', kind='web', label='', engine='x', marked=False) for i in range(5)]
    check('rerank: the model score decides the order', sx.order('q', cs)[0]['url'] == 'https://a.example/3')
    cs[3]['marked'] = True; cs[1]['snippet'] = 'good'
    check('rerank: a "warning" label still pulls a result down (10 - 2 < 9)', sx.order('q', cs)[0]['url'] == 'https://a.example/1')
    sx.round = 1; pg = sx.load(dict(url='https://securedrop.org/directory/', title='t', snippet='', kind='web', label='', engine='x', marked=False))
    check('cleaner: the main text replaces the full page text when it is long enough', pg and pg[1].startswith('MAIN TEXT') and sx.cleaned == 1)
    class BadRR:
        def score(self, q, t): raise RuntimeError('boom')
    class BadExtras(FakeExtras): rr = BadRR()
    sb = S.Scout({'question': 'q', 'profile': 'short', 'network': 'warp'}, tmp / 'rr2', chat=FakeQwen(), fetcher=scout_fetch, engines=ENG, extras=BadExtras())
    check('rerank: a failing reranker falls back to word overlap (logged)', len(sb.order('q', cs)) == 5 and any(e['kind'] == 'rerank_failed' for e in sb.events))

    # 4. first_json handles trailing braces / extra prose objects
    check('json: first_json ignores trailing extra braces and later text',
          S.first_json('Note: {"a": 1, "b": "x"} see also {broken') == {'a': 1, 'b': 'x'})

    # 5. Live FTS5 passage retrieval finds facts buried past PAGE_CHARS (12,000)

    seen_prompts = []
    def long_chat(msgs, max_tokens):
        seen_prompts.append(msgs[-1]['content'])
        if 'Write exactly' in msgs[-1]['content']:
            return json.dumps({'queries': [{'kind': 'web', 'q': 'securedrop signing key'}]}), 10, 10
        if 'Pick up to' in msgs[-1]['content']:
            return json.dumps({'read': [0]}), 10, 10
        if 'Summarise what this page' in msgs[-1]['content']:
            return json.dumps({'relevant': True, 'summary': 'ok', 'notes': [{'claim': 'SecureDrop uses SHA-256 checksums', 'quote': secret_fact}]}), 10, 10
        if 'Check each claim' in msgs[-1]['content']:
            return json.dumps({'supported': [0]}), 10, 10
        return json.dumps({'report': 'Verified [n1].'}), 10, 10
    sc_long = S.Scout({'question': 'How does SecureDrop verify its release signing key?', 'profile': 'plain', 'network': 'warp'},
                      tmp / 'run-fts', chat=long_chat,
                      fetcher=lambda u, t: (json.dumps({'results': [{'title': 'Long Doc', 'url': 'https://securedrop.org/long', 'content': 'key'}]}), 'application/json', 80) if 'searxng' in u else (LONG_HTML, 'text/html', len(LONG_HTML)),
                      engines={'searxng': ENG_ALL['searxng']})
    sc_long.run()
    check('fts5: buried fact past 12,000 chars is retrieved and cited',
          len(sc_long.notes) == 1 and any(e['kind'] == 'passages_selected' for e in sc_long.events)
          and any('SHA-256 checksums' in p for p in seen_prompts if 'Summarise what this page' in p), sc_long.events)

    # 8. Multi-engine consensus boost & health check
    ded = S.dedupe([{'url': 'https://same.org/a/', 'title': 'T', 'snippet': '', 'engine': 'ahmia', 'label': '', 'marked': False, 'kind': 'onion'},
                    {'url': 'https://same.org/a', 'title': 'T', 'snippet': 'Good snippet', 'engine': 'tor66', 'label': '', 'marked': False, 'kind': 'onion'}])
    check('consensus: duplicate URLs across engines merge snippet and boost consensus count',
          len(ded) == 1 and ded[0]['consensus'] == 2 and ded[0]['snippet'] == 'Good snippet', ded)
    sc_hc = S.Scout({'question': 'q', 'profile': 'short', 'network': 'tor', 'health_check': True}, tmp / 'run-hc', chat=FakeQwen(),
                    fetcher=lambda u, t: (_ for _ in ()).throw(OSError('down')) if 'vormweb' in u else scout_fetch(u, t),
                    engines=ENG)
    hc_res = sc_hc.check_engines()
    n_before = len(sc_hc.searches)
    sc_hc.search('onion', 'securedrop')
    asked = [s['engine'] for s in sc_hc.searches[n_before:]]
    check('health: failing engine is marked dead and skipped in searches',
          not hc_res['vormweb']['ok'] and 'vormweb' in sc_hc.dead_engines and hc_res['ahmia']['ok']
          and 'ahmia' in asked and 'vormweb' not in asked, (hc_res, asked))

    # 13. Search-result quality upgrades: canon_url, source_tier/RRF, extract_page_date, Onion-Location queue, query params
    check('url: canon_url collapses www, scheme, tracking params, fragment and trailing slash',
          S.canon_url('https://www.bbc.com/news/?utm_source=x&fbclid=y#top') == S.canon_url('http://bbc.com/news')
          == 'bbc.com/news')
    c_blog = {'url': 'https://medium.com/post', 'title': 'Tor onion guide', 'snippet': 'Tor onion', 'label': '', 'marked': False, 'engine': 'searxng', 'kind': 'web'}
    c_gov = {'url': 'https://cisa.gov/tor', 'title': 'Tor onion guide', 'snippet': 'Tor onion', 'label': '', 'marked': False, 'engine': 'searxng', 'kind': 'web'}
    check('ranking: official/project sources beat blog/forum with identical text',
          S.rank('Tor onion guide', [c_blog, c_gov])[0]['url'] == 'https://cisa.gov/tor')
    check('date: extract_page_date reads meta, time[datetime] and JSON-LD',
          S.extract_page_date('<html><head><meta property="article:published_time" content="2026-10-12T08:00:00Z"></head></html>',
                              minidom.parse('<meta property="article:published_time" content="2026-10-12T08:00:00Z">')) == '2026-10-12'
          and S.extract_page_date('<script>{"datePublished":"2025-07-04T00:00:00Z"}</script>') == '2025-07-04')

    # Auto page-2 fallback when page 1 has < 4 hits
    p2_seen = []
    def p2_fetch(u, t):
        p2_seen.append(u)
        if 'pageno=2' in u:
            return json.dumps({'results': [{'title': 'P2 hit', 'url': 'https://p2.org/a', 'content': 'second page'}]}), 'application/json', 80
        return json.dumps({'results': [{'title': 'P1 hit', 'url': 'https://p1.org/a', 'content': 'first page'}]}), 'application/json', 80
    sc_p2 = S.Scout({'question': 'q', 'profile': 'plain', 'network': 'warp'}, tmp / 'run-p2', chat=FakeQwen(), fetcher=p2_fetch, engines={'searxng': ENG_ALL['searxng']})
    res_p2 = sc_p2.search('web', 'rare query')
    check('search: auto pageno=2 fallback runs when page 1 has < 4 results',
          len(res_p2) == 2 and any('pageno=2' in u for u in p2_seen), (res_p2, p2_seen))
