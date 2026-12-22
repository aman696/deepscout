"""The script scout: a whole run, budgets, fallbacks, query limits, budget rollover."""
import json

from search_base import ENG, FakeQwen, ONION_PAGE, WEB_PAGE, check, first_run, pages, scout_fetch, tmp       # puts the sources on sys.path
import scout as S


def run():
    out, status, run, notes = first_run()
    check('scout: run completes', status == 'complete', status)
    check('scout: exactly 1 web + 1 onion query in a short run (budget enforced, bad kinds ignored)', run['used_queries'] == {'web': 1, 'onion': 1}, run['used_queries'])
    srch = [json.loads(l) for l in (out / 'searches.jsonl').read_text().splitlines()]
    check('scout: the onion query went to both onion engines, the web query to SearXNG', sorted((s['kind'], s['engine']) for s in srch) ==
          [('onion', 'ahmia'), ('onion', 'vormweb'), ('web', 'searxng')], [(s['kind'], s['engine']) for s in srch])
    check('scout: reads a web page and an onion page', run['pages'] == 2, run['pages'])
    check('scout: only verbatim quotes become notes', len(notes) == 2 and all(n['verified'] for n in notes) and run['rejected_quotes'] == 1, (len(notes), run['rejected_quotes']))
    check('scout: a verbatim quote that does not support its claim is dropped', run['unsupported_notes'] == 1 and not any('500' in n['claim'] for n in notes), run['unsupported_notes'])
    check('scout: notes carry source, hash, kind and network', notes[1]['kind'] == 'onion' and notes[1]['net'] == 'tor' and len(notes[1]['page_sha256']) == 64)
    rep = (out / 'report.md').read_text()
    check('scout: report citations to unknown notes are marked', '[n1]' in rep and '[n9]' not in rep and '[unverified]' in rep, rep)
    check('scout: model tolerated prose around its JSON', run['model_calls'] >= 5 and not [e for e in run['events'] if e['kind'] not in ('fetch_failed', 'parallel_search')], run['events'])
    check('scout: fallbacks are capped (share + 3 tries per kind)', sum(1 for e in run['events'] if e['kind'] == 'fetch_failed') <= 2 * (2 + 3), len(run['events']))

    # abuse stop-list: queries and pages
    q2 = FakeQwen(plan={'queries': [{'kind': 'web', 'q': 'cp links onion'}]})
    sc2 = S.Scout({'question': 'x', 'profile': 'short', 'network': 'tor'}, tmp / 'run2', chat=q2, fetcher=scout_fetch, engines=ENG); sc2.run()
    check('scout: abuse-indicator query is never sent', not json.loads((tmp / 'run2' / 'searches.jsonl').read_text() or '[]') if (tmp / 'run2' / 'searches.jsonl').read_text() == '' else False)
    check('scout: blocked query logged', any(e['kind'] == 'query_blocked' for e in json.loads((tmp / 'run2' / 'run.json').read_text())['events']))
    BAD = '<html><head><title>x</title></head><body>free child porn here</body></html>'
    def bad_fetch(url, t):
        if url.startswith('https://securedrop.org'): return BAD, 'text/html', len(BAD)
        return scout_fetch(url, t)
    sc3 = S.Scout({'question': 'Which news organisations run SecureDrop?', 'profile': 'plain', 'network': 'warp'}, tmp / 'run3', chat=FakeQwen(), fetcher=bad_fetch, engines=ENG); sc3.run()
    r3 = json.loads((tmp / 'run3' / 'run.json').read_text())
    check('scout: abuse page dropped unread, site blocked for the run', r3['blocked_hosts'] == ['securedrop.org'] and r3['notes'] == 0, r3['blocked_hosts'])
    check('scout: plain profile = web only, no onion engines in WARP mode', r3['used_queries'] == {'web': 1, 'onion': 0} and r3['engines'] == ['searxng'], r3)
    # budgets
    clock = iter(range(0, 10**6, 400)).__next__
    class LazyQwen(FakeQwen):
        def __call__(self, msgs, mt):
            if 'Write exactly' in msgs[1]['content']: return json.dumps({'subquestions': ['only this']}), 10, 5
            return super().__call__(msgs, mt)
    sc6 = S.Scout({'question': 'Which news organisations run SecureDrop onion services?', 'profile': 'short', 'network': 'tor'}, tmp / 'run6', chat=LazyQwen(), fetcher=scout_fetch, engines=ENG); sc6.run()
    r6 = json.loads((tmp / 'run6' / 'run.json').read_text())
    check('scout: missing queries -> re-ask, then logged keyword fallback (the M6.6 first-run failure)', r6['used_queries'] == {'web': 1, 'onion': 1} and any(e['kind'] == 'fallback_queries' for e in r6['events']), r6)
    sc4 = S.Scout({'question': 'q', 'profile': 'short', 'network': 'tor'}, tmp / 'run4', chat=FakeQwen(), fetcher=scout_fetch, engines=ENG, clock=clock)
    st4 = sc4.run()
    check('scout: time budget stops the run cleanly and still writes files', st4.startswith('stopped') and (tmp / 'run4' / 'run.json').exists(), st4)
    def binfetch(url, t): raise ValueError('content type image/png not allowed (text only)')
    sc5 = S.Scout({'question': 'Which news organisations run SecureDrop?', 'profile': 'plain', 'network': 'warp'}, tmp / 'run5', chat=FakeQwen(),
                  fetcher=lambda u, t: scout_fetch(u, t) if 'searxng' in u else binfetch(u, t), engines=ENG); sc5.run()
    check('scout: non-text pages are refused, not read', any(e['kind'] == 'fetch_failed' and 'text only' in e['why'] for e in json.loads((tmp / 'run5' / 'run.json').read_text())['events']))

    # fallback to the next result when the chosen page fails
    OTHER = WEB_PAGE.replace('SecureDrop directory', 'Other page')
    def fail_first(url, t):
        if 'securedrop.org' in url: raise OSError('Tunnel connection failed: 502 Bad Gateway')
        if 'example.net/other' in url: return OTHER, 'text/html', len(OTHER)
        return scout_fetch(url, t)
    sc7 = S.Scout({'question': 'Which news organisations run SecureDrop?', 'profile': 'plain', 'network': 'warp'}, tmp / 'run7', chat=FakeQwen(), fetcher=fail_first, engines=ENG); sc7.run()
    p7 = [json.loads(l)['url'] for l in (tmp / 'run7' / 'pages.jsonl').read_text().splitlines()]
    check('scout: a failed page is replaced by the next ranked result', 'https://example.net/other' in p7, p7)
    # onion https -> http retry
    tried = []
    def https_dead(url, t):
        tried.append(url)
        if url.startswith('https://'): raise OSError('Tunnel connection failed: 502 Bad Gateway')
        return ONION_PAGE, 'text/html', len(ONION_PAGE)
    sc8 = S.Scout({'question': 'q', 'profile': 'short', 'network': 'tor'}, tmp / 'run8', chat=FakeQwen(), fetcher=https_dead, engines=ENG)
    sc8.round = 1
    onion = 'xp44cagis447k3lpb4wwhcqukix6cgqokbuys24vmxmbzmaq2gjvc2yd.onion'
    okr = sc8.read('q', dict(url=f'https://{onion}/', title='t', snippet='', kind='onion', label='', engine='ahmia', marked=False))
    check('scout: onion https that fails is retried over http', okr and tried == [f'https://{onion}/', f'http://{onion}/'] and f'http://{onion}/' in sc8.pages, tried)
    tried.clear()
    sc8.read('q', dict(url='https://dead.example.org/', title='t', snippet='', kind='web', label='', engine='searxng', marked=False))
    check('scout: clear-web https is never downgraded to http', tried and not any(u.startswith('http://') for u in tried), tried)
    EMPTY = '<html><head><title>x</title></head><body><div id="app"></div><script>load()</script></body></html>'
    okr = sc8.read('q', dict(url='http://js.example.org/', title='t', snippet='', kind='web', label='', engine='searxng', marked=False)) if not sc8.__setattr__('fetch_raw', lambda u, t: (EMPTY, 'text/html', len(EMPTY))) else None
    check('scout: JavaScript-only page counts as failed (so the next result is tried)', okr is False and 'http://js.example.org/' not in sc8.pages)

    # 6. Adaptive web/onion budget rollover (dead onion sites don't starve web pages)
    WEB4 = json.dumps({'results': [
        {'title': f'Web Page {i}', 'url': f'https://site{i}.org/p', 'content': f'Unique topic {i} fact'} for i in range(4)]})
    PAGE_TOPICS = [
        'Amnesty International publishes documentation about internet censorship monitoring and circumvention tooling across multiple regions worldwide.',
        'Reporters Without Borders advocates for legal source protection statutes and confidential digital dropboxes for investigative newsrooms.',
        'Citizen Lab researchers analyze commercial spyware forensics, indicator extraction methods, and mobile verification workflows for journalists.',
        'Freedom of the Press Foundation maintains open-source submission systems, signing keys, and cryptographic verification guides for media outlets.',
    ]
    def rollover_fetch(url, timeout):
        if url.startswith('http://searxng.cachy/'): return WEB4, 'application/json', len(WEB4)
        if 'juhanurmi' in url or 'vormweb' in url:
            t = pages['ahmia'] if 'search/?q=' in url else (pages['ahmia-home'] if 'juhanurmi' in url else pages['vorm'])
            return t, 'text/html', len(t)
        if url.startswith('https://site'):
            idx = int(url.split('site')[1][0])
            body = f'<html><head><title>Page {idx}</title></head><body><p>{PAGE_TOPICS[idx]} Additional detail paragraph number {idx} with distinct wording and verifiable facts about publication dates and technical architecture.</p></body></html>'
            return body, 'text/html', len(body)
        raise OSError('onion offline')
    sc_roll = S.Scout({'question': 'journalism onion verification', 'profile': 'short', 'network': 'tor'},
                      tmp / 'run-roll', chat=FakeQwen(), fetcher=rollover_fetch, engines=ENG)
    sc_roll.run()
    check('budget: unused dead-onion slots roll over to web pages (4/4 live pages instead of 2/4)',
          len(sc_roll.pages) == 4 and any(e['kind'] == 'budget_rolled_over' for e in sc_roll.events),
          (len(sc_roll.pages), sc_roll.events))

    sc_qp = S.Scout({'question': 'press freedom', 'profile': 'deep', 'network': 'warp'}, tmp / 'run-qp', chat=FakeQwen(), fetcher=scout_fetch, engines=ENG)
    got_qp = sc_qp._take_queries([{'kind': 'web', 'q': 'censorship report', 'categories': 'news', 'time_range': 'year', 'pageno': 2}], ['web'])
    check('params: _take_queries captures categories, time_range and pageno for search()',
          got_qp == [('web', 'censorship report')] and sc_qp.query_params[('web', 'censorship report')] == {'categories': 'news', 'time_range': 'year', 'pageno': 2},
          getattr(sc_qp, 'query_params', {}))
