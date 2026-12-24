"""Red-team prompt-injection & Phase 2 integration tests (no network, no VM, no GPU)."""
import hashlib, json, os, sys, tempfile
from pathlib import Path
from unittest import mock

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

    # 5. The verifier on its own Python: whatever goes wrong there, the gate finishes, says so in one line, and shows no result
    vdir = td / 'mc-run'; vdir.mkdir()
    def verified_by(script, find=None):
        """Real path of gate(minicheck=True) with a shell script in place of the model's Python; returns (minicheck, its lines in gate.md)."""
        py = vdir / 'python'; py.write_text('#!/bin/sh\n' + script + '\n'); py.chmod(0o755)
        with mock.patch.multiple(V, verify_model_hashes=lambda *a: (True, ''), _find_ml_python=find or (lambda: str(py)), SCORE_TIMEOUT=1,
                                 _default_hf_scorer=mock.Mock(side_effect=ModuleNotFoundError("No module named 'torch'", name='torch'))):
            r = G.gate(exp, vdir / 'clean', minicheck=True)
        return r['minicheck'], [x for x in (vdir / 'gate.md').read_text().splitlines() if 'Independent verifier' in x]
    def unchecked(got, status, why):
        mc, lines = got
        return (mc['status'], mc['flagged'], mc['scores'], len(lines)) == (status, [], {}, 1) and why in mc['reason'] and lines[0].endswith('; it checked no notes')

    got = verified_by("cat >/dev/null; echo '[0.8]'")
    check('verifier: a good answer from the other Python is used', got[0]['status'] == 'ok' and got[0]['scores'] == {'n1': 0.8}, got)
    got = {a: verified_by(f"cat >/dev/null; echo '{a}'") for a in ('5', 'null', '{"n1": 1}', '["a"]', '[null]', '[true]', '[NaN]', '[Infinity]', '[7]', '[-1]', '[0.9, 0.9]', '[]', 'hello', '')}
    check('verifier: a broken answer is an error, never a pass or a crash', all(unchecked(g, 'error', 'broken answer') for g in got.values()), got)
    twice = [dict(good_note), dict(good_note)]
    check('verifier: an id used twice keeps its lower score', V.verify_notes(twice, scorer=lambda pairs: [0.1, 0.9])['flagged'] == ['n1'])
    got = verified_by('exec sleep 20')
    check('verifier: timeout', unchecked(got, 'error', 'no answer within 1 s'), got)
    got = verified_by('echo "RuntimeError: bad weights" >&2; exit 1')
    check('verifier: a crash shows its last line', unchecked(got, 'error', 'RuntimeError: bad weights'), got)
    got = verified_by('''echo "ModuleNotFoundError: No module named 'torch'" >&2; exit 1''')
    check('verifier: a Python without torch is a missing runtime', unchecked(got, 'skipped', 'MINICHECK_PYTHON'), got)
    got = verified_by('', find=lambda: None)
    check('verifier: no other Python at all', unchecked(got, 'skipped', 'MINICHECK_PYTHON'), got)
    link = vdir / 'venv-python'; link.symlink_to(sys.executable)
    with mock.patch.object(V.sp, 'run', return_value=mock.Mock(returncode=0, stdout='[0.8]', stderr='')) as ran:
        got = verified_by('', find=lambda: str(link))
    check('verifier: a venv whose python is a link to this one is still used', got[0]['status'] == 'ok' and ran.call_args.args[0][0] == str(link), got)
    env = ran.call_args.kwargs['env']
    check('verifier: its Python sees no GPU and stays offline', env['CUDA_VISIBLE_DEVICES'] == '' and env['HF_HUB_OFFLINE'] == '1' and env.get('PATH') == os.environ.get('PATH'))
    with mock.patch.object(V, 'verify_model_hashes', side_effect=OSError(5, 'Input/output error')):
        res = G.gate(exp, vdir / 'clean', minicheck=True)
    check('verifier: a disk error while hashing does not stop the gate', res['ok'] is mc_res['ok'] and res['minicheck']['status'] == 'error' and 'Input/output error' in res['minicheck']['reason'], res['minicheck'])

print('REDTEAM & PHASE2 UNIT:', 'PASS' if ok_all else 'FAIL')
sys.exit(0 if ok_all else 1)
