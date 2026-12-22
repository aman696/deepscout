"""Shared by the search_*_tests.py files: check(), the temp folder, fixtures, a fake Qwen, a fake fetch, a scripted agent.
No VM, no network, no Qwen."""
import json, os, re, sys, tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE.parent
sys.path.insert(0, str(SRC))
import engines as E, scout as S           # noqa: E402
import agent_scout as A                    # noqa: E402
import calendar
E.NOW = calendar.timegm((2026, 12, 2, 0, 0, 0))     # fixtures' Ahmia 'last seen' dates are Dec 1 and Dec 16, 2026

tmp = Path(tempfile.mkdtemp(prefix='cachy-search-', dir=os.environ.get('TMPDIR', '/tmp')))
FX = HERE / 'fixtures'
ok_all = True
def check(name, cond, detail=''):
    global ok_all
    ok_all &= bool(cond); print(('PASS ' if cond else 'FAIL ') + name + (f'  [{detail}]' if detail and not cond else ''))


def all_passed(): return ok_all


# ------------------------------------------------------------------ engines and their result pages
ENG_ALL, errs = E.load(SRC / 'engines')
ENG = {k: ENG_ALL[k] for k in ('searxng', 'ahmia', 'vormweb')}      # the scout scenarios below use the original three
pages = {'ahmia-home': (FX / 'ahmia-home.html').read_text(), 'ahmia': (FX / 'ahmia-results.html').read_text(),
         'vorm': (FX / 'vormweb-results.html').read_text()}
SD_API_FX = json.dumps([
    {'title': 'The Guardian', 'onion_address': 'xp44cagis447k3lpb4wwhcqukix6cgqokbuys24vmxmbzmaq2gjvc2yd.onion',
     'onion_name': 'theguardian.securedrop.tor.onion', 'landing_page_url': 'https://www.theguardian.com/securedrop',
     'description': 'UK investigative newspaper.'},
    {'title': 'ProPublica', 'onion_address': 'p53lf57qovyuvwsc6xnrppyply3vtqm7l6pcobkmyqsiofyeznfu5uqd.onion',
     'onion_name': 'propublica.securedrop.tor.onion', 'landing_page_url': 'https://www.propublica.org/tips/',
     'description': 'Nonprofit investigative newsroom.'},
    {'title': 'Invalid Entry', 'onion_address': 'shortv2.onion', 'description': 'Should be dropped'},
])
DANEX_FX = ('<div class="top_bar" style="display:none;"><div id="top-bar-first"><a class="titles" href="/redir?url=https://link.webropolsurveys.com/S/1">Survey</a></div></div>'
            '<div class="serp"><a class="titles" href="/redir?q=securedrop&url=http://cy6wj77vryhcyh6go576hxycjz4wxlo4s5vevdinkw3armwzty5jozyd.onion&name=2600">2600 SecureDrop</a>'
            '<div class="webUrl">http://cy6wj77vryhcyh6go576hxycjz4wxlo4s5vevdinkw3armwzty5jozyd.onion</div><p class="snippet">Submit tips securely to 2600.</p>'
            '<a class="titles" href="/redir?q=securedrop&url=http://sdolvtfhatvsysc6l34d65ymdwxcujausv7k5jk4cy5ttzhjoi6fzvyd.onion/directory/">Directory - SecureDrop</a>'
            '<p class="snippet">Official directory of newsrooms.</p></div>')
TORGOL_FX = ('<article class="result-card"><a class="result-title" href="http://fpfjxcrmw437h6z2xl3w4czl55kvkmxpapg37bbopsafdu7q454byxid.onion/tech/">Freedom of the Press</a>'
             '<p class="result-snippet">Tools for journalists and whistleblowers.</p></article>'
             '<article class="result-card"><a class="result-title" href="http://sdolvtfhatvsysc6l34d65ymdwxcujausv7k5jk4cy5ttzhjoi6fzvyd.onion/">SecureDrop</a>'
             '<p class="result-snippet">Open-source whistleblower submission system.</p></article>')
FXP = {n: (FX / f'{n}-results.html').read_text() for n in ('tor66', 'onionland', 'excavator')}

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


_first = None
def first_run():
    """The short run that the scout, gate and audit checks look at (made once, after the engine checks)."""
    global _first
    if _first: return _first
    out = tmp / 'run1'
    q = FakeQwen()
    sc = S.Scout({'question': 'Which news organisations run SecureDrop onion services?', 'profile': 'short', 'network': 'tor'}, out,
                 chat=q, fetcher=scout_fetch, engines=ENG)
    status = sc.run()
    run = json.loads((out / 'run.json').read_text())
    notes = [json.loads(l) for l in (out / 'dossier.jsonl').read_text().splitlines()]
    _first = out, status, run, notes
    return _first


class ScriptedAgent:
    """Plays the model: each step is a function of the last observation."""
    def __init__(self, steps): self.steps, self.obs, self.n = steps, [], 0; self.helper = FakeQwen()
    def __call__(self, msgs, mt):
        if msgs[0]['content'] != A.SYSTEM: return self.helper(msgs, mt)
        self.obs.append(msgs[-1]['content']); self.msgs = msgs
        f = self.steps[self.n] if self.n < len(self.steps) else (lambda o: {'action': 'search', 'args': {'kind': 'web', 'q': 'again'}})
        self.n += 1; a = f(self.obs[-1])
        return a if isinstance(a, str) else 'Okay: ' + json.dumps(a), 50, 10


mk = lambda i, c, q, u, lab='': dict(id=i, claim=c, quote=q, title='t', url=u, label=lab)

long_filler = ('Unrelated boilerplate paragraph about gardening and weather patterns in autumn. ' * 250)
secret_fact = 'The official SecureDrop release signing key uses RSA and publishes SHA-256 checksums for verification.'
LONG_HTML = f'<html><head><title>Long Doc</title></head><body><p>{long_filler}</p><p>{secret_fact}</p></body></html>'
