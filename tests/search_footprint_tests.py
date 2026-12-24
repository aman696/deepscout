"""Footprint runs: the token rules, what is sent, what is written down, what the gate refuses. Only made-up people."""
import contextlib, importlib.util, io, json, re, shutil, signal, time
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from search_base import ENG_ALL, SRC, check, tmp       # puts the sources on sys.path
import footprint as F
import footprint_scout as FS
import gate as G

TOKEN = 'anna@example.com'
H = {c: f'http://{c * 56}.onion' for c in 'abcdefg'}
# Everything here that is not the token must never be written to a file.
LEAKS = ['hunter2', 'sunshine', 'Tr0ub4dor', '5f4dcc3b5aa765d61d8327deb882cf99', '4111', '1111 1111', 'bob@', 'carol', 'dave', '151 2345', 'moonlight', 'letmein', 'qwertz']
DUMP = ('<html><head><title>Dump of anna@example.com:letmein</title></head><body><p>This is the leaked list of users from the forum at shop.example.com today.</p>'
        '<pre>bob@example.com:qwertz\nAnna@Example.com:hunter2\ncarol|5f4dcc3b5aa765d61d8327deb882cf99\n</pre>'
        '<table><tr><th>Email</th><th>Password</th></tr><tr><td>anna@example.com</td><td>sunshine</td><td>4111 1111 1111 1111</td></tr>'
        '<tr><td>dave@example.com</td><td>moonlight</td></tr></table></body></html>')
PROSE = ('<html><head><title>Forum</title></head><body><p>You can write to anna@example.com if you have a question about the garden. '
         'Her friend is bob@example.com and his number is +49 151 2345678.</p><p>password: Tr0ub4dor</p></body></html>')
OTHER = '<html><head><title>List of carol and dave</title></head><body><p>Here is xanna@example.com and anna@example.com.br, both of them are other people.</p></body></html>'
BAD = f'<html><body><p>free child porn here for {TOKEN}</p></body></html>'
PAGES = {H['a'] + '/dump': DUMP, H['b'] + '/': PROSE, H['c'] + '/': OTHER, H['d'] + '/': BAD}


class Net:
    """Torgol answers with the given results; every request is recorded."""
    def __init__(self, urls, pages=PAGES, snippet=f'found {TOKEN}:hunter2 and bob@example.com:qwertz'): self.seen, self.pages, self.urls, self.snippet = [], pages, urls, snippet
    def __call__(self, url, timeout):
        self.seen.append(url)
        if 'torgol' in url:
            t = '<html><body>' + ''.join(f'<article class="result-card"><a class="result-title" href="{u}">{self.snippet}</a><p class="result-snippet">{self.snippet}</p></article>' for u in self.urls) + '</body></html>'
        elif url in self.pages: t = self.pages[url]
        elif urlsplit(url).hostname in ENGINE_HOSTS: t = '<html><body><form id="searchForm"><input type="hidden" name="k" value="v"></form></body></html>'
        else: raise OSError('no route to bob@example.com:hunter2')
        return t, 'text/html', len(t)


ENGINE_HOSTS = {urlsplit(e.cfg['search_url'].replace('{q}', 'x')).hostname for e in ENG_ALL.values()}
LINKS = list(PAGES) + [H['e'] + '/down', H['f'] + '/user?email=carol@example.com', 'https://clear.example.com/x']


def scout(name, net, token=TOKEN, **job):
    sc = FS.FootprintScout(dict(footprint=token, network='tor', **job), tmp / name / 'out', chat=lambda *a: 1 / 0, fetcher=net, engines=ENG_ALL)
    return sc, tmp / name / 'out'


def exports(out): return {f.name: f.read_text() for f in out.iterdir()}
def rows(out, f): return [json.loads(x) for x in (out / f).read_text().splitlines()]


def token_rules():
    good = {'anna@example.com': 'email', 'a.b-c_d@mail.example.com': 'email', 'anna_99': 'handle', 'a.b-c': 'handle', '+4915123456789': 'phone', '1234567': 'phone', '123456': 'handle'}
    check('footprint: one email, handle or phone number is a token', {t: F.token_kind(t) for t in good} == good, {t: F.token_kind(t) for t in good})
    bad = ['', 'ab', 'x' * 41, 'a' * 95 + '@example.com', 'Anna Example', 'anna,bob', 'anna;bob', 'anna/bob', 'anna+bob', 'anna@example.com,bob', 'anna@example.com+bob', 'anna+bob@example.com',
           'anna@example.com bob@example.com', '"anna"', "anna'", 'anna\n', 'anna\nbob', '\tanna', 'anna@example.com\n', '-anna', '--net', '--keep', '-1234567', '+49 151 234567', '+123456', '+1234567890123456',
           '4111111111111111', '4111-1111-1111-1111', '...', 'anna@example', 'anna@@example.com', 'anna@b@example.com', 'änna', '１２３４５６７', 'anna\x00', 'anna\u200b', None, 5, ['anna']]
    check('footprint: everything else is not', not [t for t in bad if F.token_kind(t)], [t for t in bad if F.token_kind(t)])


def host_side():
    spec = importlib.util.spec_from_file_location('research_fp', SRC / 'research.py'); R = importlib.util.module_from_spec(spec); spec.loader.exec_module(R)
    calls = []; manifests = []; jobs = []; gates = []
    def cachy(*a, **k):
        calls.append(a[0])
        if a[0] == 'create': manifests.append(open(a[1]).read())
        if a[0] == 'import': jobs.append(json.loads(open(a[2] + '/job.json').read()))
        return R.sp.CompletedProcess(a, 0, '', '')
    def touched(what, answer): return lambda *a, **k: (calls.append(what), answer)[1]
    def main(*argv, sx='stopped'):
        calls.clear(); err = io.StringIO()
        old = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)}
        with mock.patch.multiple(R, JOBS=tmp / 'fp-jobs', cachy=cachy, qwen_up=touched('qwen', True), verify_engine=touched('engine', (True, '')), searxng=touched('searxng', None),
                                 state=lambda n: sx if n == 'searxng' else None), \
                mock.patch.object(R.G, 'gate', side_effect=lambda *a, **k: (gates.append(k), dict(ok=True, notes=0, sites={}, refused_notes=0, engine_health={}, minicheck=None))[1]), \
                contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            try: rc = R.main(['run', *argv])
            except SystemExit as e: rc = e.code
        for s, h in old.items(): signal.signal(s, h)
        return rc, err.getvalue()
    refused = [('Anna Example',), ('',), ('a,b@example.com',), ('anna\n',), (TOKEN, '--net', 'internet'), (TOKEN, '--driver', 'agent'), (TOKEN, '--driver', 'hybrid')]
    got = [(main('fp', '--footprint', *a), list(calls)) for a in refused] + [(main('fp', q, '--footprint', TOKEN), list(calls)) for q in ('who is this', '')] + [(main('fp', '--footprint', '--keep'), list(calls)), (main('fp', '--footprint=-x1'), list(calls))]
    check('footprint: bad token, question, --net internet, agent and hybrid stop before a VM, SearXNG or the model is touched',
          all(r[0] in (1, 2) and not c for r, c in got) and not (tmp / 'fp-jobs' / 'fp').exists(), got)
    check('footprint: the error does not repeat the token', 'Anna' not in got[0][0][1])
    rc, err = main('good', '--footprint', TOKEN, '--net', 'tor')
    check('footprint: the VM gets the token, Tor, no model and no SearXNG', rc == 0 and jobs[-1] == dict(footprint=TOKEN, network='tor', log_exit_ip=True, export_snapshots=True)
          and 'model = false\n' in manifests[-1] and 'services = []\n' in manifests[-1] and 'network = "tor"\n' in manifests[-1] and not {'qwen', 'engine', 'searxng'} & set(calls) and gates[-1]['footprint'] == TOKEN, (rc, err, jobs, manifests, calls))
    rc, err = main('normal', '--net', 'tor', 'who runs it?', '--extras', 'off')
    want = ('name = "scout-normal"\nbase = "%s"\ndisks = []\nmodel = true\ntool_profile = "scout"\ncpus = 2\nmemory = "2048M"\nstorage = "1G"\nnetwork = "tor"\nservices = ["searxng"]\n\n' % R.BASE).rstrip('\n') + '\n'
    check('footprint: a normal run keeps its manifest, job and start of SearXNG', rc == 0 and manifests[-1] == want and list(jobs[-1]) == ['question', 'profile', 'driver', 'network', 'health_check', 'append_only', 'inline_support', 'log_exit_ip', 'export_snapshots']
          and {'qwen', 'engine', 'searxng'} <= set(calls) and gates[-1]['footprint'] is None, (rc, err, manifests[-1:], jobs[-1:]))
    check('footprint: a normal run without a question is still a usage error', main('none')[0] == 2 and not calls)


def requests():
    net = Net(LINKS); sc, out = scout('fp-run', net); status = sc.run()
    engine = [u for u in net.seen if urlsplit(u).hostname in ENGINE_HOSTS]
    sent = [v for u in engine for k, vs in parse_qs(urlsplit(u).query, keep_blank_values=True).items() if (k, vs) != ('k', ['v']) for v in vs]
    onion = {n for n, e in ENG_ALL.items() if e.kind == 'onion' and not e.cfg['static']}
    check('footprint: every query is exactly the token, once for each onion engine', status == 'complete' and sent == [TOKEN] * len(onion) and set(sc.engines) == onion, (status, sent, sorted(sc.engines)))
    allowed = set(engine) | set(PAGES) | {H['e'] + '/down'}
    check('footprint: nothing else is requested: no SearXNG, clear web, archive, or link with someone\'s data', set(net.seen) <= allowed and not any('searxng' in u or 'archive.org' in u or 'carol' in u for u in net.seen), set(net.seen) - allowed)
    for q in ('securedrop', TOKEN + ' leak', TOKEN.upper(), 'bob@example.com'):
        n = len(net.seen); sc.search('onion', q)
        check(f'footprint: another query is not sent ({q})', len(net.seen) == n)
    sc.job['footprint'] = sc.token = 'Anna Example'; n = len(net.seen); sc.search('onion', 'Anna Example')
    check('footprint: the token itself is checked again before it is sent', len(net.seen) == n)
    net2 = Net([]); s2, _ = scout('fp-phone', net2, '+4915123456789'); s2.run()
    check('footprint: a phone number arrives with its + at the engines', {v for u in net2.seen for v in parse_qs(urlsplit(u).query).get('q', [])} == {'+4915123456789'}, net2.seen)
    calls = []
    for f in (lambda: sc.ask('plan', 'x'), lambda: sc.chat([], 1)):
        try: f()
        except RuntimeError: calls.append(1)
    check('footprint: the model is never asked', len(calls) == 2 and json.loads((out / 'run.json').read_text())['model_calls'] == 0 and (out / 'transcript.jsonl').read_text() == '')
    for bad in (dict(network='warp'), dict(driver='agent'), dict(question='q'), dict(footprint='a b')):
        try: FS.FootprintScout(dict(dict(footprint=TOKEN, network='tor'), **bad), tmp / 'fp-bad', fetcher=net, engines=ENG_ALL); ok = False
        except ValueError: ok = True
        check(f'footprint: the scout refuses {bad}', ok)
    return out


def written(out):
    ex = exports(out); found = [(f, w) for f, t in ex.items() for w in LEAKS if w.lower() in t.lower()]
    check('footprint: no secret and no other person in any export', not found, [(f, w, ex[f][:1500]) for f, w in found][:2])
    notes = rows(out, 'dossier.jsonl'); snaps = {s['url']: s['text'] for s in rows(out, 'snapshots.jsonl')}
    check('footprint: notes only from the two pages with an exact mention', {n['url'] for n in notes} == set(snaps) == {H['a'] + '/dump', H['b'] + '/'}, notes)
    check('footprint: the quote stands in the snapshot, short, with the fixed claim', all(n['quote'] in snaps[n['url']] and len(n['quote']) <= 300 and re.search(TOKEN, n['quote'], re.I) and n['claim'] == f'{TOKEN} is mentioned on this page' for n in notes), notes)
    q = ' '.join(n['quote'] for n in notes)
    check('footprint: sentences stay readable, marks show what went', 'if you have a question about the garden.' in q and '[other person]' in q and 'Anna@Example.com:[removed]' in q, q)
    run = json.loads(ex['run.json'])
    check('footprint: a blocked page stays blocked', run['blocked_hosts'] == ['d' * 56 + '.onion'] and H['d'] + '/' not in snaps, run['blocked_hosts'])
    check('footprint: a result that names the token but could not be read is listed as such', [(u['url'], u['why']) for u in run['unread']] == [(H['e'] + '/down', 'could not be loaded')], run['unread'])
    res = G.gate(out, tmp / 'fp-run' / 'clean', footprint=TOKEN)
    text = ''.join((tmp / 'fp-run' / f).read_text() for f in ('gate.md', 'gate.json', 'page_texts.jsonl'))
    check('footprint: the gate accepts the run as it is', res['ok'] and res['notes'] == len(notes) and not res['refused'] and len(res['unread']) == 1 and not res['report_check'], (res['refused'], res['unread'], res['report_check']))
    check('footprint: nothing leaks through the gate\'s own files', not [w for w in LEAKS if w.lower() in text.lower()])


def redaction():
    def one(text, token='annas'): return F.excerpts(text, token)
    secret = 'sunshine'
    layouts = ['annas:{s}', 'annas | {s}', 'annas;{s}', 'annas,{s}', 'annas\t{s}', 'annas {s}', 'annas    {s}', 'annas----{s}', '{s}:annas', '{s}|annas', 'annas : {s}', 'annas={s}', 'annas\uff1a{s}', 'annas/{s}', '"annas":"{s}"', 'annas | | {s}',
               'https://shop.example.com/login:annas:{s}', "(1,'annas','{s}','Anna')", 'Username: annas\nPassword: {s}', 'annas\npassword\n{s}', 'login annas pass\u200bword: {s}', '{{"password":"{s}","user":"annas"}}',
               'user annas pwd={s}', 'annas:\n{s}', 'the login of annas is known and the password is {s} for all of them', 'annas has the hash: {s} and more', 'annas: {s} is the login for the forum and it is new',
               'bob:{s} and the user annas is in the list of the forum', 'annas:Anna:{s}:Berlin', 'annas | Anna | {s} | this is the user of the forum and he is new']
    left = [(x, v) for x in layouts for s in (secret, 'Hunter2!', '5f4dcc3b5aa765d61d8327deb882cf99', '$2b$12$abcdefghijklmnopqrstuv') for v in one('Some text about the list of the forum.\n' + x.format(s=s) + '\nbob:moonlight') if s.lower() in v.lower() or 'moonlight' in v]
    check('footprint: a secret beside the token goes in every layout', not left, left[:5])
    missed = [x for x in layouts if not one('Some text about the list of the forum.\n' + x.format(s=secret))]
    check('footprint: and the mention itself stays', not missed, missed)
    check('footprint: a token that is itself the value of a password is no mention', one('password: annas') == [] and one('bob@example.com password=annas') == [])
    q = one('annas is known to bob@example.com, call +49 151 2345678 or 0151 234 56 78, or pay with 4111 1111 1111 1111 on 2026-03-04.')[0]
    check('footprint: other people\'s addresses, phones and cards go, dates stay', q == 'annas is known to [other person], call [other person] or [other person], or pay with [removed] on 2026-03-04.', q)
    say = lambda tok, t: bool(F.mention(tok).search(t))
    check('footprint: whole words only', [say('annas', t) for t in ('see Annas.', '@annas', 'annas_x', 'xannas', 'annas@example.com', 'annas.com', 'annas-x', 'b.annas')] == [True, True] + [False] * 6)
    check('footprint: phones by their digits', [say('+4915123456789', t) for t in ('+49 151 234 567 89', '0049-151-23456789', '4915123456789', '+49 (0)151 23456789', '+49 151 2345678', '+49 151 23456789 0', '149 151 23456789')] == [True] * 4 + [False] * 3)
    check('footprint: a phone number as the token is not taken for another person', one('You can call +49 151 23456789 for the garden and the house.', '+4915123456789') == ['You can call +49 151 23456789 for the garden and the house.'])
    t = time.monotonic(); big = ('annas:' + 'a-' * 400 + ' ' * 5000 + '1 ' * 3000 + '"' * 3000 + 'password' * 300) * 60 + '\n' + 'annas' * 50000
    F.excerpts(big, 'annas'); F.excerpts('annas ' + '1-' * 500000, 'annas'); F.excerpts(' ' * 2_000_000, '1234567'); F.columns('<td' * 300000)
    check('footprint: hostile pages of 2 MB are done in seconds', time.monotonic() - t < 10, time.monotonic() - t)


def gate_refuses(out):
    note = next(n for n in rows(out, 'dossier.jsonl') if n['url'] == H['b'] + '/')
    ok = f'write to {TOKEN} now and then'
    def gated(name, footprint=TOKEN, snap=None, report='# R\n', **kw):
        d = tmp / name / 'out'; shutil.copytree(out, d); n = dict(note, quote=ok, **kw)
        (d / 'dossier.jsonl').write_text(json.dumps(n) + '\n'); (d / 'report.md').write_text(report)
        (d / 'snapshots.jsonl').write_text(json.dumps(dict(page_sha256=n['page_sha256'], url=n['url'], text=snap or n['quote'])) + '\n')
        return G.gate(d, footprint=footprint)
    check('footprint gate: a clean note passes', gated('fpg-ok')['notes'] == 1)
    bad = [f'{TOKEN}:sunshine', f'{TOKEN} | sunshine', f'user {TOKEN} password: sunshine', f'{TOKEN} and bob@example.com', f'{TOKEN} 5f4dcc3b5aa765d61d8327deb882cf99', f'{TOKEN} or +49 151 2345678', f'sunshine:{TOKEN}', f'{TOKEN}\u200b:sunshine', f'{TOKEN} bob:sunshine', 'nothing about this person here']
    # The snapshot is good here, so that the note's own check must refuse it.
    got = {q: G._footprint_note(dict(note, quote=q), TOKEN) for q in bad}
    check('footprint gate: a note with a secret, another person or no mention is refused', all(got.values()), got)
    kept = [q for i, q in enumerate(bad) if (r := gated_quote(out, note, q, i))['notes'] or 'sunshine' in json.dumps(r)]
    check('footprint gate: the same through the whole gate', not kept, kept)
    check('footprint gate: another claim, or an address with a login, is refused', gated('fpg-c', claim='Anna lives in Berlin')['notes'] == 0 and gated('fpg-u', url=H['b'] + '/?password=sunshine')['notes'] == 0)
    r = gated('fpg-s', snap=ok + f' {TOKEN}:sunshine'); check('footprint gate: page text with a pair is refused', r['notes'] == 0 and r['page_texts']['n'] == 0, r['refused'])
    r = gated('fpg-r', report=f'{TOKEN}:sunshine'); check('footprint gate: so is a report', not r['ok'] and any(x['file'] == 'report.md' for x in r['refused']), r['refused'])


def gated_quote(out, note, q, i):
    d = tmp / f'fpq{i}' / 'out'; shutil.copytree(out, d); (d / 'report.md').write_text('# R\n')
    (d / 'dossier.jsonl').write_text(json.dumps(dict(note, quote=q)) + '\n')
    (d / 'snapshots.jsonl').write_text(json.dumps(dict(page_sha256=note['page_sha256'], url=note['url'], text=q)) + '\n')
    res = G.gate(d, footprint=TOKEN)
    assert G.gate(d)['notes'] == 1, 'a normal run does not know these rules'
    return res


def run():
    token_rules(); host_side(); out = requests(); written(out); redaction(); gate_refuses(out)
