"""research.py on the host (clean-up after a kill, hash-checked extras) and the evaluation tools."""
import json, os

from search_base import ENG_ALL, FakeQwen, SRC, SX, WEB_PAGE, check, tmp       # puts the sources on sys.path


def run():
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

    # answer keys and scorer
    _ss = _iu.spec_from_file_location('score_t', SRC / 'eval' / 'score.py'); SC = _iu.module_from_spec(_ss); _ss.loader.exec_module(SC)
    check('answer keys: one entry per test question, every fact has keywords', sorted(k for k in SC.KEYS if k.startswith('q')) == [f'q{i:02d}' for i in range(1, len(SC.QUESTIONS) + 1)] and all(f['any'] for k, v in SC.KEYS.items() if k.startswith('q') for f in v))
    check('scorer: short keywords match whole words only; long ones match word starts', SC.hit('DW', 'the dw site') and not SC.hit('DW', 'they dwell') and SC.hit('censor', 'censorship in iran') and not SC.hit('Tor', 'a torrent site'))
    f_, t_, _ = SC.score('q01', [{'claim': 'The Guardian runs SecureDrop, listed in the directory', 'quote': 'Freedom of the Press Foundation'}])
    check('scorer: counts the facts covered by the notes', (f_, t_) == (3, 4), (f_, t_))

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

    lock_lines = [l for l in (SRC / 'deps' / 'deps.lock').read_text().splitlines() if l.strip() and not l.startswith('#')]
    check('deps: pypdfium2 wheel pinned in deps.lock with valid sha256',
          any('wheels/pypdfium2-' in l and len(l.split()[0]) == 64 for l in lock_lines), lock_lines[-3:])
