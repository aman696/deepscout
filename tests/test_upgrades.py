"""Unit tests for the 2026-12-20 deepscout upgrades (LLM profiles, fail-closed Tor HTTP,
lang detection, exit IP, stale pages, HybridScout, eval tools, prune, stop-list)."""
import hashlib, json, os, sys, tempfile, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import agent_scout as A       # noqa: E402
import engines as E           # noqa: E402
import gate as G              # noqa: E402
import research as R          # noqa: E402
import scout as S             # noqa: E402
from eval import review_sheet as RS   # noqa: E402
from eval import score as SC          # noqa: E402

ok_all = True
def check(name, cond, detail=''):
    global ok_all
    ok_all &= bool(cond)
    print(('PASS ' if cond else 'FAIL ') + name + (f' ({detail})' if not cond and detail else ''))


class FakeExtras:
    trafilatura = None; rr = None; pdf = None; status = {'extras': 'fake'}


class FakeEngine:
    def __init__(self, name, kind, hits):
        self.name, self.kind, self.cfg = name, kind, {'supports_params': []}
        self._hits = hits
    def usable(self, net):
        return self.kind == 'web' or net == 'tor'
    def search(self, fetch, q, params=None):
        return list(self._hits)


with tempfile.TemporaryDirectory() as td:
    td = Path(td)

    # 1. LLM profiles
    s = S.Scout({'question': 'test', 'network': 'tor'}, td / 's1', engines={}, extras=FakeExtras())
    check('llm: summarize uses temp<=0.1 and reasoning off', s.llm_profile('summarize') == (0.1, 'off'))
    check('llm: support uses temp=0.0 and reasoning off', s.llm_profile('support') == (0.0, 'off'))
    s2 = S.Scout({'question': 'test', 'network': 'tor', 'thinking_effort': 'medium'}, td / 's2', engines={}, extras=FakeExtras())
    check('llm: plan honors opt-in thinking_effort', s2.llm_profile('plan') == (0.2, 'medium'))
    check('llm: summarize stays off even with thinking_effort', s2.llm_profile('summarize') == (0.1, 'off'))

    # 2. Language detection
    check('lang: English detected', S.detect_lang('The organization says that this guide is for readers with privacy needs and explains how they can verify sources from official pages safely.') == 'en')
    check('lang: Persian detected', S.detect_lang('سازمان‌های خبری برای ارتباط امن با منابع از این ابزار استفاده می‌کنند ' * 3) == 'fa')
    check('lang: Russian detected', S.detect_lang('Организация использует защищённые каналы связи для журналистов ' * 3) == 'ru')
    check('lang: Chinese detected', S.detect_lang('新闻机构使用安全渠道来保护消息来源并验证地址。' * 5) == 'zh')

    # 3. Clear-web http:// fails closed over Tor (no plaintext retry)
    seen = []
    def fail_fetcher(url, timeout):
        seen.append(url)
        raise OSError('conn refused')
    sc_tor = S.Scout({'question': 'test', 'network': 'tor', 'wayback_fallback': False}, td / 's3',
                     fetcher=fail_fetcher, engines={}, extras=FakeExtras())
    got = sc_tor.load({'url': 'http://plain.example.org/doc', 'title': 't', 'kind': 'web', 'label': '', 'engine': 'x'})
    check('tor: clear-web http tries ONLY https and fails closed', got is None and seen == ['https://plain.example.org/doc'], seen)

    # 4. Exit IP logging
    def ip_fetch(url, timeout):
        return '{"IP":"185.220.101.42"}', 'application/json', 22
    sc_ip = S.Scout({'question': 'test', 'network': 'tor', 'log_exit_ip': True}, td / 's4',
                    fetcher=ip_fetch, engines={}, extras=FakeExtras())
    check('exit_ip: records IPv4 from check.torproject.org', sc_ip.record_exit_ip() == '185.220.101.42')

    # 6. Long-page second slice summarization
    body = ('Paragraph about alpha privacy guidance for journalists. ' * 260) + (' UNIQUE TAIL FACT: SecureDrop uses two air-gapped servers. ' * 80)
    calls_seen = []
    def lp_chat(msgs, max_tokens):
        p = msgs[-1]['content']
        if 'Check each claim' in p:
            return '{"supported":[0,1],"unsupported":[]}', 10, 10
        calls_seen.append('UNIQUE TAIL FACT' in p)
        if 'UNIQUE TAIL FACT' in p:
            return json.dumps({'relevant': True, 'summary': 'Tail info', 'notes': [{'claim': 'SecureDrop uses two air-gapped servers.', 'quote': 'UNIQUE TAIL FACT: SecureDrop uses two air-gapped servers.'}]}), 10, 10
        return json.dumps({'relevant': True, 'summary': 'Head info', 'notes': [{'claim': 'Paragraph about alpha privacy guidance.', 'quote': 'Paragraph about alpha privacy guidance for journalists.'}]}), 10, 10
    def lp_fetch(url, timeout):
        return f'<html><title>Long Guide</title><body><p>{body}</p></body></html>', 'text/html', len(body)
    sc_lp = S.Scout({'question': 'alpha', 'network': 'tor', 'long_page_chunks': True}, td / 's6',
                    chat=lp_chat, fetcher=lp_fetch, engines={}, extras=FakeExtras())
    sc_lp.read('alpha', {'url': 'https://long.example.org/', 'title': 'Long', 'kind': 'web', 'label': '', 'engine': 'x'})
    check('long_page: second slice summarizes tail fact', len(calls_seen) == 2 and any(calls_seen) and any('air-gapped' in n['claim'] for n in sc_lp.notes), (calls_seen, sc_lp.notes))

    # 7. Gate: optional note metadata + stale page flag + exit_ip rendering
    raw_g = td / 'gate_raw'; raw_g.mkdir()
    sha = hashlib.sha256(b'page').hexdigest()
    note = dict(id=1, claim='SecureDrop launched in 2013.', quote='SecureDrop launched in 2013.',
                url='https://old.example.org/p', title='Old Page', page_sha256=sha,
                fetched='2026-12-20T00:00:00Z', kind='web', label='', net='tor', round=1, verified=True,
                published='2021-05-01', lang='es', translation='SecureDrop launched in 2013 (EN).', tier='project')
    (raw_g / 'dossier.jsonl').write_text(json.dumps(note) + '\n')
    (raw_g / 'snapshots.jsonl').write_text(json.dumps({'page_sha256': sha, 'url': note['url'], 'text': note['quote']}) + '\n')
    (raw_g / 'pages.jsonl').write_text(json.dumps({'url': note['url'], 'published': '2021-05-01'}) + '\n')
    (raw_g / 'report.md').write_text('SecureDrop launched in 2013 [n1].\n')
    (raw_g / 'run.json').write_text(json.dumps({'question': 'when?', 'dossier_version': 2, 'exit_ip': '198.51.100.9'}))
    gres = G.gate(raw_g, td / 'gate_clean')
    gmd = (td / 'gate_raw').parent / 'gate.md'
    # gate() writes gate.md beside clean/, i.e. td / 'gate.md'
    md_text = gmd.read_text() if gmd.is_file() else ''
    check('gate: optional metadata accepted & stale page flagged',
          gres['ok'] and gres['notes'] == 1 and note['url'] in gres['stale_pages'] and '[old: 2021-05-01]' in md_text and '198.51.100.9' in md_text,
          (gres, md_text[:200]))

    # 7b. Security regressions (audit 2026-12-20): run.json markdown/HTML/ANSI escape, missing snapshots, empty dir, path traversal, model quoting
    evil_run = td / 'evil_run'; evil_run.mkdir()
    (evil_run / 'dossier.jsonl').write_text(json.dumps(note) + '\n')
    (evil_run / 'snapshots.jsonl').write_text(json.dumps({'page_sha256': sha, 'url': note['url'], 'text': note['quote']}) + '\n')
    (evil_run / 'run.json').write_text(json.dumps({
        'status': 'ok ![x](http://198.51.100.7/t.png) <img src=http://198.51.100.7/i> \x1b[31m',
        'profile': 'short <script>alert(1)</script>',
        'engine_errors': {'e': '![y](http://198.51.100.7/e.png)'},
        'blocked_hosts': ['bad![z](http://198.51.100.7/b.png)'],
        'timing': {'model_s': '![t](http://198.51.100.7/m.png)', 'net_wait_s': 0, 'other_s': 0},
    }))
    er = G.gate(evil_run, td / 'evil_clean')
    emd = (td / 'gate.md').read_text()
    import re as _re
    has_live = bool(_re.search(r'(?<!\\)!\[|<img|<script|\x1b', emd))
    check('security: gate.md neutralizes images/HTML/ANSI in run.json and rejects control chars',
          not er['ok'] and not has_live and any(r['file'] == 'run.json' for r in er['refused']), (er['ok'], has_live, emd[:300]))

    no_snap = td / 'no_snap'; no_snap.mkdir()
    (no_snap / 'dossier.jsonl').write_text(json.dumps(note) + '\n')
    (no_snap / 'run.json').write_text(json.dumps({'question': 'q'}))
    ns = G.gate(no_snap, td / 'no_snap_clean')
    check('security: gate refuses run missing snapshots.jsonl by default', not ns['ok'] and ns['notes'] == 0, ns)

    empty_dir = td / 'empty_dir'; empty_dir.mkdir()
    ed = G.gate(empty_dir, td / 'empty_clean')
    check('security: gate refuses empty export directory', not ed['ok'], ed)

    bidi_s = G.safe('hi \u202ereverse\u009b\u200f http://198.51.100.7/x www.example.com')
    check('security: safe() strips bidi/C1/RLM controls and defangs bare URLs & www.',
          '\u202e' not in bidi_s and '\u009b' not in bidi_s and '\u200f' not in bidi_s and 'http://198.51.100.7' not in bidi_s and 'www.example.com' not in bidi_s, repr(bidi_s))
    rep_s = G.safe_report('See http://198.51.100.7/a and www.example.com \u200f')
    check('security: safe_report() defangs bare URLs/www. and strips RLM',
          'http://198.51.100.7' not in rep_s and 'www.example.com' not in rep_s and '\u200f' not in rep_s, repr(rep_s))
    check('i18n: Arabic/Persian notes with U+200E/U+200F pass text_problem()',
          G.text_problem('موقع\u200f اخبار\u200e آمن') is None)

    import types
    trav_ok = True
    for fn in (R.approve, R.build, R.show):
        try:
            fn(types.SimpleNamespace(name='../evil'))
            trav_ok = False
        except R.ResearchError:
            pass
    check('security: research.py approve/build/show reject ../evil', trav_ok)
    model_rej = False
    try:
        R.run(types.SimpleNamespace(name='okname', model='m;id', net='tor', question='q', profile='short', driver='script', engines=None, keep=False))
    except R.ResearchError:
        model_rej = True
    check('security: research.py rejects shell chars in --model', model_rej)

    # 8. HybridScout (breadth -> depth)
    fake_html = ('<html><title>SD Guide</title><body><main>'
                 '<p>SecureDrop is an open-source whistleblower submission system built for newsrooms worldwide.</p>'
                 '<p>Journalists verify the official onion address before publishing it on their website, and readers check the key fingerprint before uploading sensitive documents.</p>'
                 '</main><a href="http://sdtest22222222222222222222222222222222222222222222222222.onion/">Official Onion</a></body></html>')
    eng_web = FakeEngine('searxng', 'web', [{'url': 'https://freedom.press/sd', 'title': 'SD Guide', 'snippet': 'whistleblower system', 'kind': 'web', 'label': '', 'engine': 'searxng', 'marked': False}])
    def h_chat(msgs, max_tokens):
        p = msgs[-1]['content']
        if 'Write exactly' in p: return json.dumps({'queries': [{'kind': 'web', 'q': 'securedrop'}]}), 10, 10
        if 'Pick up to' in p: return json.dumps({'read': [0]}), 10, 10
        if 'Summarise what this page' in p:
            return json.dumps({'relevant': True, 'summary': 'SD overview', 'notes': [{'claim': 'SecureDrop is an open-source whistleblower submission system.', 'quote': 'SecureDrop is an open-source whistleblower submission system built for newsrooms worldwide.'}]}), 10, 10
        if 'Check each claim' in p: return json.dumps({'supported': [0], 'unsupported': []}), 10, 10
        if 'Verified notes:' in p: return json.dumps({'report': 'SecureDrop is open-source [n1].'}), 10, 10
        return json.dumps({'thought': 'done', 'action': 'finish', 'args': {}}), 10, 10
    def h_fetch(url, timeout):
        return fake_html, 'text/html', len(fake_html)
    hs = A.HybridScout({'question': 'What is SecureDrop?', 'network': 'tor', 'profile': 'plain'}, td / 'hyb',
                       chat=h_chat, fetcher=h_fetch, engines={'searxng': eng_web}, extras=FakeExtras())
    hst = hs.run()
    check('hybrid: breadth reads & saves note, depth finishes cleanly',
          hst == 'complete' and len(hs.notes) == 1 and any(e['kind'] == 'hybrid_breadth_done' for e in hs.events),
          (hst, hs.notes, hs.events))

    # 8b. A picked page that fails: the next result is tried, and the depth phase is shown the unopened results
    rows_f = [{'url': f'https://site{i}.example/a', 'title': f'Result {i}', 'snippet': 'whistleblower system', 'kind': 'web', 'label': '', 'engine': 'searxng', 'marked': False} for i in range(6)]
    seen_f = []
    def f_chat(msgs, max_tokens):
        if 'Phase 1 (breadth)' in msgs[-1]['content']: seen_f.append(msgs[-1]['content'])
        return h_chat(msgs, max_tokens)
    def f_fetch(url, timeout):
        if url == tried_f[0]: raise OSError('HTTP Error 429')
        return h_fetch(url, timeout)
    tried_f = ['']
    hf = A.HybridScout({'question': 'What is SecureDrop?', 'network': 'tor', 'profile': 'plain', 'wayback_fallback': False}, td / 'hyb-f',
                       chat=f_chat, fetcher=lambda u, t: (tried_f.__setitem__(0, tried_f[0] or u), f_fetch(u, t))[1],
                       engines={'searxng': FakeEngine('searxng', 'web', rows_f)}, extras=FakeExtras())
    hf.run()
    check('hybrid: after a failed page the next result is read', len(hf.pages) == 1 and any(e['kind'] == 'fetch_failed' for e in hf.events), (list(hf.pages), hf.events))
    unread = [c['url'] for c in hf.results.values() if c['url'] not in hf.pages]
    check('hybrid: unopened results are listed for the depth phase, failed one left out',
          bool(seen_f) and tried_f[0] not in seen_f[0] and sum(u in seen_f[0] for u in unread) == len(unread) - 1 and 'R3 (web)' in seen_f[0], seen_f[:1])

    # 8c. Ranking: "verified" helps only on topic; web and onion results do not compete for the reranker's places
    eq = 'Epstein files dark web onion site documents leaked'
    sdrop = [dict(url=f'http://{chr(97 + i) * 56}.onion/', title=f'Paper {i} | SecureDrop', snippet=f'Official SecureDrop instance (p{i}.securedrop.tor.onion)', kind='onion', label='verified', engine='securedrop', marked=False) for i in range(15)]
    lib_h = 'epsteincofr3' + 'a' * 36 + '5dbxsid2'
    lib_x = dict(url='http://' + 'x' * 56 + '.onion/out/abc', title='Epstein Library', snippet='http://epsteincofr3........5dbxsid2.onion/ mirror of the files', kind='onion', label='', engine='excavator', marked=False)
    lib_v = dict(url=f'http://{lib_h}.onion/', title='Epstein Library', snippet='', kind='onion', label='', engine='vormweb', marked=False)
    check('rank: off-topic verified entries do not beat a matching page', S.rank(eq, sdrop + [lib_v])[0] is lib_v)
    check('rank: verified entries still lead for SecureDrop questions', S.rank('SecureDrop onion sites of newspapers', [lib_v] + sdrop)[0]['label'] == 'verified')
    dd = S.dedupe([lib_x, lib_v])
    check('dedupe: a shortened Excavator address takes the full one from another engine', len(dd) == 1 and dd[0]['url'] == lib_v['url'] and dd[0]['consensus'] == 2, dd)
    check('dedupe: without a match the Excavator link stays', S.dedupe([lib_x])[0]['url'] == lib_x['url'])
    class CountRR:
        def __init__(self): self.sizes = []
        def score(self, q, docs): self.sizes.append(len(docs)); return [1.0] * len(docs)
    class RRExtras(FakeExtras):
        status = {'reranker': 'bge-m3'}
    ex_rr = RRExtras(); ex_rr.rr = CountRR()
    so = S.Scout({'question': eq, 'network': 'tor', 'profile': 'short'}, td / 'ord', engines={}, extras=ex_rr)
    many = [dict(lib_v, url=f'https://w{i}.example/', kind='web') for i in range(30)] + [dict(lib_v, url=f'http://o{i}.onion/') for i in range(30)]
    check('order: 24 web and 24 onion results are scored, none lost', len(so.order(eq, many)) == 60 and ex_rr.rr.sizes == [24, 24], ex_rr.rr.sizes)
    # 8d. Matching results that were not read reach the host; read, blocked and off-topic ones do not
    un = A.HybridScout({'question': eq, 'network': 'tor', 'profile': 'short'}, td / 'unr', engines={}, extras=FakeExtras())
    un.results = {'R1': lib_v, 'R2': lib_x, 'R3': dict(lib_v, url='http://read.onion/'), 'R4': dict(lib_v, url='http://bad.onion/'), 'R5': sdrop[0]}
    un.outcome = {lib_v['url']: 'could not be loaded', 'http://read.onion/': 'read', 'http://bad.onion/': 'blocked'}
    un.write('# x\n', 'complete')
    ur = json.loads((td / 'unr' / 'run.json').read_text())['unread']
    check('unread: lists matching unread results with the reason', [(u['url'], u['why']) for u in ur] == [(lib_v['url'], 'could not be loaded'), ('http://epsteincofr3........5dbxsid2.onion/', 'not opened')], ur)
    ug = G.clean_unread(ur + [{'title': 'pthc archive', 'url': 'http://z.onion/', 'kind': 'onion', 'why': 'not opened'}, {'title': 'x', 'url': 'javascript:1', 'kind': 'web', 'why': 'not opened'},
                              {'title': 'a\x1b[31m', 'url': 'http://y.onion/', 'kind': 'onion', 'why': 'not opened'}, 'junk'])
    check('gate: unread results pass the stop-list, URL and control-character checks', ug == ur, ug)

    # 10. Eval quality metrics & review sheet
    qm = SC.quality_metrics(
        [{'id': 1, 'kind': 'onion', 'page_sha256': sha, 'claim': 'x'}, {'id': 2, 'kind': 'web', 'page_sha256': 'b'*64, 'claim': 'y'}],
        {'multi_source_notes': 1, 'report_check': []},
        {'rejected_quotes': 1, 'unsupported_notes': 1, 'events': [{'kind': 'agent_summary', 'valid_turn_rate': 0.875}]},
    )
    check('eval: quality metrics computed', qm['unique_onion_pages'] == 1 and qm['unsupported_rate'] == 0.25 and qm['valid_turn_rate'] == 0.875, qm)
    rows = RS.build_rows(td)  # uses td/clean/dossier.jsonl
    check('eval: review sheet renders markdown and csv', len(rows) == 0 or 'Manual Review' in RS.render_markdown(rows))
    (td / 'job_rs' / 'clean').mkdir(parents=True)
    (td / 'job_rs' / 'clean' / 'dossier.jsonl').write_text(json.dumps(note) + '\n')
    rs_rows = RS.build_rows(td / 'job_rs')
    check('eval: review sheet reads gated dossier', len(rs_rows) == 1 and 'useful' in RS.render_markdown(rs_rows) and 'id,kind,site' in RS.render_csv(rs_rows))

    # 11. research.py prune_jobs
    old_job = td / 'jobs' / 'oldjob' / 'export' / 'out'; old_job.mkdir(parents=True)
    old_tr = old_job / 'transcript.jsonl'; old_tr.write_text('x')
    os.utime(old_tr, (time.time() - 40 * 86400, time.time() - 40 * 86400))
    new_job = td / 'jobs' / 'newjob' / 'export' / 'out'; new_job.mkdir(parents=True)
    new_tr = new_job / 'transcript.jsonl'; new_tr.write_text('y')
    rem = R.prune_jobs(30, root=td / 'jobs')
    check('research: prune removes old transcript and keeps recent one', not old_tr.exists() and new_tr.exists() and len(rem) == 1, rem)

    # 12. Stop-list false-positive & true-positive review
    check('stoplist: benign cybersecurity/journalism phrases allowed',
          all(S.blocked(t) is None for t in [
              'child safety protection report by UNICEF',
              'underage drinking prevention laws in Europe',
              'whistleblower leaks archive using SecureDrop',
              'cryptography paper on elliptic curves and Tor onion routing',
              'CP/M operating system documentation and links',
          ]))
    check('stoplist: explicit CSAM indicator phrases blocked',
          all(S.blocked(t) == 'child-abuse' for t in [
              'download csam links here',
              'pthc archive',
          ]))

    news = 'He was charged with possession of child pornography, police said.'
    check('stoplist: legal term allowed on reporting sites only',
          all(S.blocked(news, u) is None for u in ['https://en.wikipedia.org/wiki/X', 'https://www.justice.gov/a', 'https://www.bbc.com/n']) and
          all(S.blocked(news, u) == 'child-abuse' for u in ['', 'http://en.wikipedia.org/x', 'https://evilwikipedia.org/', 'https://x.medium.com/', 'https://wikipedia.org.evil.net/',
                                                            'http://' + 'a' * 56 + '.onion/', 'https://' + 'a' * 56 + '.onion/']))
    bbc = 'https://www.bbcnewsd73hkzno2ini43t4gblxvycyac5aw4gnv7t2rccijh7745uqd.onion/news'
    check('stoplist: official news onion mirrors count as reporting sites, for the legal term only',
          S.blocked(news, bbc) is None and S.blocked('pthc archive', bbc) == 'child-abuse' and S.blocked(news, bbc.replace('bbcnews', 'bbcnewz')) == 'child-abuse')
    check('stoplist: "cp-porn" in a link list blocks the page, on reporting sites too; "cp" alone does not',
          S.blocked('/xhamster /cp-porn /x') == S.blocked('cp porn', bbc) == 'child-abuse' and S.blocked('cp a.txt b.txt; CP violation; cpporno') is None)
    # 12a. The gate hands on the text of accepted pages, never of refused ones, and outside clean/
    gp = td / 'gp' / 'out'; gp.mkdir(parents=True)
    rows = [('https://ok.example/a', 'Good page \u202eabout SecureDrop.'.replace('\u202e', '\u200e')), ('https://bad.example/b', 'pthc archive'),
            ('https://key.example/c', '-----BEGIN OPENSSH PRIVATE KEY-----'), ('javascript:alert(1)', 'text')]
    (gp / 'snapshots.jsonl').write_text(''.join(json.dumps({'page_sha256': hashlib.sha256(t.encode()).hexdigest(), 'url': u, 'text': t}) + '\n' for u, t in rows))
    gres = G.gate(gp, td / 'gp' / 'clean')
    got_p = [json.loads(x) for x in (td / 'gp' / 'page_texts.jsonl').read_text().splitlines()]
    check('gate: page_texts.jsonl holds accepted pages only, beside clean/', got_p == [{'url': 'https://ok.example/a', 'text': 'Good page about SecureDrop.'}] and gres['page_texts']['n'] == 1 and
          'page_texts.jsonl' not in gres['clean_sha256'], got_p)
    def titled(t):
        (gp / 'pages.jsonl').write_text(json.dumps({'url': rows[0][0], 'title': t}) + '\n')
        G.gate(gp, td / 'gp' / 'clean')
        return json.loads((td / 'gp' / 'page_texts.jsonl').read_text().splitlines()[0]).get('title')
    check('gate: a page title passes the same checks as the text',
          titled(' Directory ') == 'Directory' and [titled(t) for t in ('x' * 301, 'pthc archive', 'a\x1b[2J', 7, ' ')] == [None] * 5)
    check('stoplist: other patterns stay blocked on reporting sites',
          all(S.blocked(t, 'https://en.wikipedia.org/wiki/X') == 'child-abuse' for t in ['pthc archive', 'csam links', news + ' preteen porn']))

    # 12b. Real HTTP client: redirects are followed, error pages are errors (a test proxy answers for site.example)
    import gzip, http.server, threading, urllib.error
    from unittest import mock
    class Px(http.server.BaseHTTPRequestHandler):
        def log_message(self, *x): pass
        def do_GET(self):
            path = self.path.split('site.example', 1)[-1]
            self.send_response({'/blog': 301, '/lan': 302, '/gone': 404}.get(path, 200))
            if path in ('/blog', '/lan'): self.send_header('Location', '/blog/' if path == '/blog' else 'http://127.0.0.1/x')
            self.send_header('Content-Type', 'text/html'); self.end_headers()
            body = f'<html><body>page {path}</body></html>'.encode(); self.wfile.write(gzip.compress(body) if path == '/gz' else body)
    psrv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Px); threading.Thread(target=psrv.serve_forever, daemon=True).start()
    ht = S.Scout({'question': 'q', 'network': 'warp', 'profile': 'short'}, td / 'http', engines={}, extras=FakeExtras())
    def status_of(path):
        try: r = ht._http_get('http://site.example' + path, 5); return r[3], r[0]
        except urllib.error.HTTPError as e: return e.code, ''
    with mock.patch.dict(os.environ, {'http_proxy': f'http://127.0.0.1:{psrv.server_address[1]}', 'no_proxy': ''}):
        got = {x: status_of(x) for x in ('/blog', '/gone', '/lan', '/ok', '/gz')}
    psrv.shutdown()
    check('http: redirects are followed to the final page', got['/blog'] == ('http://site.example/blog/', '<html><body>page /blog/</body></html>'), got)
    check('http: 404 is an error, not page text; redirect to loopback refused', got['/gone'][0] == 404 and got['/lan'][0] == 302 and 'page /ok' in got['/ok'][1], got)
    check('http: a gzip body sent without being asked for (Wayback) is unpacked', 'page /gz' in got['/gz'][1], got['/gz'])
    # 12b2. Stray control characters (PDF line ends, bidi marks) are cleaned in the scout, so the gate keeps the page
    ctl = S.Scout({'question': 'q', 'network': 'warp', 'profile': 'short'}, td / 'ctl', engines={}, extras=FakeExtras(),
                  fetcher=lambda u, t: ('PUBLIC LAW 119-38 \r\nThe records\x00 shall be \u202ereleased\u2028 in full.\x0c ' * 8, 'text/plain', 900))
    lc = ctl.load({'url': 'https://www.congress.example/law.pdf', 'title': 'Law\x07', 'kind': 'web', 'snippet': '', 'label': '', 'engine': 'x'})
    check('scout: page text and title pass the gate\'s control-character check', bool(lc) and not G.CTRL.search(lc[1] + lc[0]['title']) and 'PUBLIC LAW 119-38 \nThe records' in lc[1], lc and lc[1][:120])
    # 12c. Forums (Discourse) keep the readable text in <noscript>
    para = 'The November release brings a new kernel and installer changes. ' * 6
    ns = S.Scout({'question': 'q', 'network': 'warp', 'profile': 'short'}, td / 'ns', engines={}, extras=FakeExtras(),
                 fetcher=lambda u, t: (f'<html><head><title>T</title></head><body><script>x</script><noscript><div><p>{para}</p></div></noscript></body></html>', 'text/html', 900))
    lg = ns.load({'url': 'https://forum.example.org/t/1', 'title': 'T', 'kind': 'web', 'snippet': '', 'label': '', 'engine': 'x'})
    check('scout: text inside <noscript> is used when the page has no other text', bool(lg) and 'November release' in lg[1], [e for e in ns.events if e['kind'] == 'fetch_failed'])

    # 13. Phase 0: all_json multi-action detection + deterministic loop breaker
    multi = S.all_json('{"thought":"open","action":"open","args":{"id":"R1"}}\n{"thought":"save","action":"note","args":{"page":"P1"}}')
    check('phase0: all_json finds multiple JSON action objects', len(multi) == 2 and multi[0]['action'] == 'open' and multi[1]['action'] == 'note', multi)
    ag_p0 = A.AgentScout({'question': 'q', 'network': 'tor', 'profile': 'short'}, td / 'p0', engines={}, extras=FakeExtras())
    msgs_p0 = [{'role': 'system', 'content': A.SYSTEM}]
    ag_p0.chat = lambda m, mt: ('{"thought":"a","action":"open","args":{"id":"R1"}}\n{"thought":"b","action":"note","args":{"page":"P1"}}', 10, 10)
    act_p0 = ag_p0.turn(msgs_p0)
    check('phase0: multi-JSON turn warns model instead of silently dropping',
          act_p0 is not None and ag_p0.multi_json_turns == 1 and 'Dropped: note' in ag_p0._turn_note,
          (ag_p0.multi_json_turns, ag_p0._turn_note))
    h1, s1 = ag_p0._check_loop({'action': 'search', 'args': {'kind': 'web', 'q': 'dup'}}, 'No web results')
    h2, s2 = ag_p0._check_loop({'action': 'search', 'args': {'kind': 'web', 'q': 'dup'}}, 'No web results')
    h3, s3 = ag_p0._check_loop({'action': 'search', 'args': {'kind': 'web', 'q': 'dup'}}, 'No web results')
    check('phase0: loop breaker warns on 2nd repeat and stops on 3rd',
          (not h1 and not s1) and ('LOOP WARNING' in h2 and not s2) and s3,
          ((h1, s1), (h2, s2), (h3, s3)))

    # 14. Phase 1: compact state block + KV-safe compaction valve
    ag_nat = A.AgentScout({'question': 'q', 'network': 'tor', 'profile': 'short', 'append_only': True, 'compact_after_chars': 200}, td / 'nat', engines={}, extras=FakeExtras())
    ag_nat.subquestions = [{'q': 'Who runs SecureDrop?', 'status': 'answered'}, {'q': 'What onion URL?', 'status': 'open'}]
    ag_nat.recent_errors = ['Could not open R2: timeout']
    ag_nat.total_turns = 4; ag_nat.valid_turns = 4
    sb = ag_nat.state_block()
    check('phase1: state_block renders sub-questions, dead ends, and format ratio',
          '[x] Who runs SecureDrop?' in sb and '[ ] What onion URL?' in sb and 'Dead ends:' in sb and 'Format OK: 4/4' in sb, sb)
    msgs_nat = [{'role': 'system', 'content': A.SYSTEM}, {'role': 'user', 'content': 'q'}]
    # Compaction safety valve triggers only when prompt exceeds compact_after_chars
    for k in range(6):
        ag_nat.observe(msgs_nat, f'P{k} long page\n' + ('x' * 80))
    check('phase1: compaction valve masks old observations past threshold',
          ag_nat.compactions >= 1 and '(shortened)' in msgs_nat[2]['content'],
          (ag_nat.compactions, msgs_nat[2]['content'][:100]))

    # 15. verify_engine returns (bool, str) cleanly
    ok_ve, msg_ve = R.verify_engine(59999)
    check('phase0: verify_engine fails cleanly on unused port', (ok_ve is False) and isinstance(msg_ve, str) and bool(msg_ve), (ok_ve, msg_ve))
    # ... and a missing gate file is a refusal, not a pass
    from unittest import mock
    with tempfile.TemporaryDirectory() as empty, mock.patch.object(R, 'TOP', Path(empty)), mock.patch.object(R.Path, 'home', return_value=Path(empty)):
        ok_ng, msg_ng = R.verify_engine(59999)
    check('phase0: verify_engine refuses when the gate file is missing', ok_ng is False and 'not found' in msg_ng, (ok_ng, msg_ng))

    # 16. Paths: the parent repo keeps cachy.py in vm/ and the engine gate in vm/relay/; storage locations follow the environment
    import contextlib, importlib.util, io
    check('paths: cachy.py is taken from vm/', R.CACHY[-1] == str(R.TOP / 'vm' / 'cachy.py'), R.CACHY)
    with tempfile.TemporaryDirectory() as fh, mock.patch.object(R, 'TOP', Path(fh) / 'none'), mock.patch.object(R.Path, 'home', return_value=Path(fh)):
        gf = Path(fh) / 'cachyos-replica' / 'vm' / 'relay' / 'engine_gate.py'; gf.parent.mkdir(parents=True)
        gf.write_text("def verify_port(port): return False, {'problems': [f'fallback gate saw {port}']}\n")
        fb = R.verify_engine(59999)
    check('paths: engine gate falls back to ~/cachyos-replica/vm/relay', fb == (False, 'fallback gate saw 59999'), fb)
    def load_r(**kv):
        with mock.patch.dict(os.environ, kv):
            for k in ('CACHY_RESEARCH_HOME', 'CACHY_RESEARCH_JOBS', 'DEEPSCOUT_DEPS'):
                if k not in kv: os.environ.pop(k, None)
            sp_ = importlib.util.spec_from_file_location('research_env', ROOT / 'research.py'); m = importlib.util.module_from_spec(sp_); sp_.loader.exec_module(m)
        return m
    for nm, m in (('unset', load_r()), ('empty', load_r(CACHY_RESEARCH_HOME='', CACHY_RESEARCH_JOBS='', DEEPSCOUT_DEPS=''))):
        check(f'env: {nm} variables give the defaults on /mnt/shared', [str(m.HOME), str(m.JOBS), str(m.DEPS)] ==
              ['/mnt/shared/AI/vm/cachy-research', '/mnt/shared/AI/vm/cachy-research-jobs', '/mnt/shared/AI/vm/deepscout-deps'], (m.HOME, m.JOBS, m.DEPS))
    m = load_r(CACHY_RESEARCH_HOME=str(td / 'eh'), CACHY_RESEARCH_JOBS=str(td / 'ej'), DEEPSCOUT_DEPS=str(td / 'ed'))
    with mock.patch.object(m.Path, 'is_dir', return_value=False), mock.patch.object(m.Path, 'mkdir'):      # /mnt/shared not mounted
        moved = m.env()['CACHY_HOME']
        with mock.patch.object(m, 'JOBS', Path('/mnt/shared/AI/vm/cachy-research-jobs')):
            try: m.env(); half = 'allowed'
            except m.ResearchError as e: half = str(e)
    check('env: overrides are used, and need no /mnt/shared when both folders are elsewhere', moved == str(td / 'eh') and (m.JOBS, m.DEPS) == (td / 'ej', td / 'ed'), moved)
    check('env: a folder still on an unmounted /mnt/shared is refused', 'not mounted' in half, half)

    # 17. Per-engine health counters (scout side)
    he = lambda c: urllib.error.HTTPError('http://e/', c, 'x', {}, None)
    got = [E.outcome(x) for x in (None, TimeoutError('t'), urllib.error.URLError(TimeoutError('t')), urllib.error.URLError('refused'), he(503), ConnectionResetError(), KeyError('k'), E.PageError('p'))]
    check('health: outcomes are sorted into the four counters', got == ['ok', 'timeout', 'timeout', 'http_err', 'http_err', 'http_err', 'parse_err', 'parse_err'], got)
    real, _ = E.load(ROOT / 'engines')
    def answer(eng, page):
        try: return real[eng].search(lambda u: page, 'q')
        except E.PageError as x: return str(x)
    check('health: a valid empty list is fine; a page that is not results is an error',
          [answer('searxng', '{"results": []}'), answer('searxng', '<html>busy</html>'), answer('torgol', '<html><body>No results</body></html>'), answer('torgol', '')]
          == [[], 'answer is not JSON', [], 'answer is not HTML'])
    replies = {'searxng': ['{"results": []}', '{"results": []}', '<html>', TimeoutError('t')], 'torgol': [he(502), S.BudgetSpent('time budget')]}
    def feed(url, timeout):
        r = replies['searxng' if 'searxng' in url else 'torgol'].pop(0)
        if isinstance(r, Exception): raise r
        return r, 'text/html', len(r)
    sh = S.Scout({'question': 'q', 'network': 'tor', 'profile': 'short'}, td / 'health', chat=lambda *a: ('{}', 1, 1), fetcher=feed,
                 engines={k: real[k] for k in ('searxng', 'torgol')}, extras=FakeExtras())
    sh.search('web', 'one'); sh.search('web', 'two'); sh.search('web', 'three', params={'pageno': 2})
    sh.search('onion', 'one')
    try: sh.search('onion', 'two'); spent = False
    except S.BudgetSpent: spent = True
    sh.write('# r', 'complete'); hr = json.loads((td / 'health' / 'run.json').read_text())['engine_health']
    check('health: run.json counts every request (page 2 too), not a spent budget', spent and hr ==
          {'searxng': {'ok': 2, 'timeout': 1, 'http_err': 0, 'parse_err': 1}, 'torgol': {'ok': 0, 'timeout': 0, 'http_err': 1, 'parse_err': 0}}, hr)
    replies['torgol'] = [TimeoutError('t')]; replies['searxng'] = ['{"results": []}']
    sp2 = S.Scout({'question': 'q', 'network': 'tor', 'profile': 'short'}, td / 'health2', chat=lambda *a: ('{}', 1, 1), fetcher=feed,
                  engines={k: real[k] for k in ('searxng', 'torgol')}, extras=FakeExtras())
    sp2.check_engines()
    check('health: the start probe is counted', sp2.engine_health['torgol']['timeout'] == 1 and sp2.engine_health['searxng']['ok'] == 1, sp2.engine_health)

    # 18. Health data at the gate: hostile until proven otherwise
    def gated(name, **run):
        raw = td / name / 'out'; raw.mkdir(parents=True)
        for f in ('dossier.jsonl', 'snapshots.jsonl'): (raw / f).write_text('')
        (raw / 'run.json').write_text(json.dumps(dict(question='q', **run)))
        return G.gate(raw), (td / name / 'gate.md').read_text()
    gr, gm = gated('h-good', engine_health={'searxng': {'ok': 4, 'timeout': 0, 'http_err': 0, 'parse_err': 0}, 'ahmia': {'ok': 2, 'timeout': 1, 'http_err': 0, 'parse_err': 0}})
    check('gate: engine health in gate.json and on one line of gate.md', gr['ok'] and '\n- engines: ahmia 2 ok, 1 timeout; searxng 4 ok\n' in gm and gr['engine_health']['ahmia']['timeout'] == 1, gm[:900])
    gr, gm = gated('h-old')
    check('gate: an old run.json without health still passes', gr['ok'] and gr['engine_health'] == {} and 'engines:' not in gm)
    evil = '![x](http://198.51.100.7/a.png)'
    gr, gm = gated('h-evil', engine_health={
        'searxng': {'ok': 3, 'timeout': -1, 'http_err': 10**30, 'parse_err': True, evil: 1, 'pwned': 9}, evil: {'ok': 7}, 'nosuch': {'ok': 7}, '../ahmia': {'ok': 7},
        'ahmia': {'ok': '5', 'timeout': 1.5, 'http_err': [1], 'parse_err': None}, 'tor66': evil, 'danex': [1], 'vormweb': None, 'torgol': {'ok': G.HEALTH_MAX + 1, 'timeout': G.HEALTH_MAX}})
    check('gate: hostile health data is dropped without failing the gate', gr['ok'] and gr['engine_health'] == {'searxng': {'ok': 3}, 'torgol': {'timeout': G.HEALTH_MAX}}, gr['engine_health'])
    check('gate: no guest string reaches gate.md or gate.json', not any(w in gm + json.dumps(gr) for w in ('198.51.100.7', 'nosuch', 'pwned')) and '- engines: searxng 3 ok; torgol 10000 timeout\n' in gm)
    junk = [gated(f'h-junk{i}', engine_health=v) for i, v in enumerate(([], 'x', 5, None, True, [{'searxng': {'ok': 1}}], {}))]
    check('gate: health of the wrong type is ignored', all(r['ok'] and r['engine_health'] == {} and 'engines:' not in t for r, t in junk))
    gr, gm = gated('h-ansi', engine_health={'\x1b[31msearxng': {'ok': 1}, 'ahmia': {'ok': 1, '\x1b]0;pwn\x07': 1}})
    check('gate: ANSI in a health name is never shown, and run.json is still refused for it', not gr['ok'] and '\x1b' not in gm and 'pwn' not in gm and gr['engine_health'] == {'ahmia': {'ok': 1}}, gr['engine_health'])

    # 19. cachy-research prints the same line on stderr, from the gate's cleaned copy
    def fake_vm(*args, timeout=600, check=True):
        if args[0] == 'export':
            d = Path(args[args.index('--out') + 1]) / 'out'; d.mkdir(parents=True)
            for f in ('dossier.jsonl', 'snapshots.jsonl'): (d / f).write_text('')
            (d / 'run.json').write_text(json.dumps({'question': 'q', 'engine_health': {'searxng': {'ok': 4}, 'ahmia': {'ok': 2, 'timeout': 1}, evil: {'ok': 1}}}))
        return R.sp.CompletedProcess(args, 0, 'run.json\n' if args[0] == 'exec' else '', '')
    import signal
    old = {sg: signal.getsignal(sg) for sg in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)}
    err = io.StringIO()
    with mock.patch.multiple(R, JOBS=td / 'rjobs', cachy=fake_vm, qwen_up=lambda: True, verify_engine=lambda port=8095: (True, ''), state=lambda n: 'running' if n == 'searxng' else None), \
            contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
        rc = R.main(['run', 'health', 'q', '--extras', 'off'])
    for sg, h in old.items(): signal.signal(sg, h)
    check('research: one engines line on stderr', rc == 0 and err.getvalue().count('engines:') == 1 and 'cachy-research: engines: ahmia 2 ok, 1 timeout; searxng 4 ok\n' in err.getvalue() and '198.51' not in err.getvalue(), err.getvalue())

print('UPGRADES UNIT:', 'PASS' if ok_all else 'FAIL')
sys.exit(0 if ok_all else 1)
