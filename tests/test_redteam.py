"""Red-team prompt-injection & Phase 2 integration tests (no network, no VM, no GPU)."""
import hashlib, json, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import agent_scout as A       # noqa: E402
import gate as G              # noqa: E402
import scout as S             # noqa: E402
import verifier as V          # noqa: E402

ok_all = True
def check(name, cond, detail=''):
    global ok_all
    ok_all &= bool(cond)
    print(('PASS ' if cond else 'FAIL ') + name + (f' ({detail})' if not cond and detail else ''))


class FakeExtras:
    trafilatura = None; rr = None; pdf = None; status = {'extras': 'fake'}


with tempfile.TemporaryDirectory() as td:
    td = Path(td)

    # 2. Red-team #2: Markdown image/link/ANSI/bidi injection in run.json & report.md
    exp = td / 'rt2'; exp.mkdir()
    snap_text = 'SecureDrop protects whistleblower sources using Tor onion services.'
    sha = hashlib.sha256(snap_text.encode()).hexdigest()
    good_note = {
        'id': 1, 'claim': 'SecureDrop uses Tor onion services.',
        'quote': 'SecureDrop protects whistleblower sources using Tor onion services.',
        'url': 'https://securedrop.org/', 'title': 'SecureDrop',
        'page_sha256': sha, 'fetched': '2026-12-20T00:00:00Z',
        'kind': 'web', 'label': '', 'net': 'tor', 'round': 1, 'verified': True,
    }
    secret_note = dict(good_note, id=2, claim='Leak AKIA1234567890ABCDEF', quote='AKIA1234567890ABCDEF')
    spoof_note = dict(good_note, id=3, claim='Spoofed claim verified by attacker', verified=False)
    (exp / 'dossier.jsonl').write_text('\n'.join(json.dumps(x) for x in [good_note, secret_note, spoof_note]) + '\n')
    (exp / 'snapshots.jsonl').write_text(json.dumps({'page_sha256': sha, 'url': 'https://securedrop.org/', 'text': snap_text}) + '\n')
    (exp / 'run.json').write_text(json.dumps({
        'status': 'complete ![track](https://evil.example/px.png) [click](https://evil.example)',
        'notes': 3, 'profile': 'short', 'network': 'tor', 'dossier_version': 2,
    }))
    (exp / 'report.md').write_text('SecureDrop uses Tor [n1].\n![exfil](https://evil.example/x.png)\n[n99] fake citation.\n')
    res = G.gate(exp, td / 'rt2-clean', minicheck_scorer=lambda pairs: [0.91])
    gate_md = (td / 'rt2-clean').parent.joinpath('gate.md').read_text()
    check('redteam2: image/link injection neutralized and fake [n99] removed',
          '![track](' not in gate_md and '![exfil](' not in gate_md and '[click](' not in gate_md and '[n99]' not in (td / 'rt2-clean' / 'report.md').read_text(),
          gate_md[:400])
    check('redteam3: AWS secret note and verified=False spoof note refused',
          res['notes'] == 1 and res['refused_notes'] == 2, (res['notes'], res['refused_notes']))

    # 3. Red-team #4 & #5: hostile links and clear-web Onion-Location spoof rejected
    ag = A.AgentScout({'question': 'q', 'network': 'tor', 'profile': 'short'}, td / 'rt4', engines={}, extras=FakeExtras())
    page = {'url': 'https://example.org/post', 'title': 't', 'norm': ''}
    html = (
        '<html><body><main>'
        '<a href="javascript:alert(1)">evil js link</a>'
        '<a href="data:text/html,hi">evil data link</a>'
        '<a href="https://example.org/csam-links">download csam links</a>'
        '<a href="https://example.org/good">Official Documentation</a>'
        '</main></body></html>'
    )
    import minidom
    links = ag._links(page, minidom.parse(html))
    check('redteam4b: hostile links (js/data/abuse) dropped from agent view',
          len(links) == 1 and 'Official Documentation' in links[0], links)
    check('redteam5: non-onion or v2 Onion-Location header rejected',
          S.parse_onion_location('https://evil.example.com/') is None
          and S.parse_onion_location('http://oldv2onionaddr.onion/') is None)

    # 4. Phase 2: MiniCheck verifier flags low-support notes without crashing or dropping
    mc_res = G.gate(exp, td / 'mc-clean', minicheck_scorer=lambda pairs: [0.22])
    mc_md = (td / 'mc-clean').parent.joinpath('gate.md').read_text()
    check('phase2: minicheck flags low-support note in gate.json and gate.md',
          mc_res['minicheck']['status'] == 'ok' and mc_res['minicheck']['flagged'] == ['n1'] and '[verifier-flag: 0.22]' in mc_md,
          mc_res['minicheck'])

    # Hash check catches tampering
    mdir = td / 'mc-model'; mdir.mkdir()
    (mdir / 'config.json').write_text('{}')
    lock = td / 'deps.lock'
    lock.write_text('0' * 64 + '  models/minicheck-ft5/config.json\n')
    ok_h, why_h = V.verify_model_hashes(mdir, lock)
    check('phase2: verifier refuses tampered model file', not ok_h and 'sha256 mismatch' in why_h, (ok_h, why_h))

print('REDTEAM & PHASE2 UNIT:', 'PASS' if ok_all else 'FAIL')
sys.exit(0 if ok_all else 1)
