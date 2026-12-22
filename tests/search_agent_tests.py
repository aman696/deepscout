"""The agent scout: the model picks each step; what it may open, note and spend."""
import json, re

from search_base import ENG, ENG_ALL, FakeQwen, LONG_HTML, ScriptedAgent, WEB_PAGE, check, scout_fetch, tmp       # puts the sources on sys.path
import scout as S
import agent_scout as A
import gate as Gt
import minidom


def run():
    # ------------------------------------------------------------------ agent scout (Qwen chooses each action)
    ONION = 'xp44cagis447k3lpb4wwhcqukix6cgqokbuys24vmxmbzmaq2gjvc2yd.onion'
    LINKED = WEB_PAGE.replace('</body>', f'<a href="http://{ONION}/">Guardian SecureDrop page</a><a href="/about">About us</a>'
                              f'<a href="javascript:x()">js</a><a href="report.pdf">Annual report PDF</a></body>')
    def agent_fetch(url, t):
        if 'securedrop.org/directory' in url: return LINKED, 'text/html', len(LINKED)
        return scout_fetch(url, t)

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
