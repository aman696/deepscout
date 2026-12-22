"""Host-side independent claim verifier using MiniCheck-FT5 (lytang/MiniCheck-Flan-T5-Large).

Design rules:
- Always runs on the HOST (never staged into the scout VM, keeps GPU free by defaulting to CPU).
- Verifies SHA-256 of every pinned file against deps/deps.lock BEFORE loading weights.
- Strictly local_files_only=True and trust_remote_code=False (never downloads or runs model repo code).
- Degrades cleanly with status='skipped' when torch/transformers are unavailable in this Python env.
"""
import hashlib, json, os, subprocess as sp, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_DEPS_LOCK = HERE / 'deps' / 'deps.lock'
DEFAULT_MODEL_DIR = Path(os.environ.get('DEEPSCOUT_MINICHECK_DIR') or Path(os.environ.get('DEEPSCOUT_DEPS') or '/mnt/shared/AI/vm/deepscout-deps') / 'models' / 'minicheck-ft5')
LOCK_PREFIX = 'models/minicheck-ft5/'
THRESHOLD = 0.5
CANDIDATE_PYTHONS = (
    os.environ.get('MINICHECK_PYTHON', ''),
    str(Path.home() / 'minicheck-env' / 'bin' / 'python'),
    '/mnt/shared/AI/tools/minicheck-env/bin/python',
)


def _find_ml_python():
    for raw in CANDIDATE_PYTHONS:
        if raw and Path(raw).is_file():
            return raw
    return None


def load_expected_hashes(deps_lock=DEFAULT_DEPS_LOCK):
    lock = Path(deps_lock)
    if not lock.is_file():
        return {}
    out = {}
    for line in lock.read_text('utf-8', 'replace').splitlines():
        s = line.strip()
        if not s or s.startswith('#'):
            continue
        parts = s.split(None, 1)
        if len(parts) == 2 and parts[1].strip().startswith(LOCK_PREFIX):
            rel = parts[1].strip()[len(LOCK_PREFIX):]
            out[rel] = parts[0].lower()
    return out


def verify_model_hashes(model_dir=DEFAULT_MODEL_DIR, deps_lock=DEFAULT_DEPS_LOCK):
    """Return (ok, problem_or_empty). Enforces exact pinned file set in model_dir (blocks unpinned safetensors hijack)."""
    mdir = Path(model_dir)
    expected = load_expected_hashes(deps_lock)
    if not expected:
        return False, 'no minicheck-ft5 entries found in deps.lock'
    if not mdir.is_dir():
        return False, f'model dir missing: {mdir}'
    actual = {p.name for p in mdir.iterdir()}
    extra = sorted(actual - set(expected))
    if extra:
        return False, f'unexpected unpinned file(s) in model dir: {extra}'
    for rel, want in sorted(expected.items()):
        p = mdir / rel
        if not p.is_file() or p.is_symlink():
            return False, f'missing or symlinked file: {rel}'
        h = hashlib.sha256()
        with open(p, 'rb') as f:
            for chunk in iter(lambda: f.read(1 << 20), b''):
                h.update(chunk)
        if h.hexdigest() != want:
            return False, f'sha256 mismatch for {rel}'
    return True, ''


def _default_hf_scorer(pairs, model_dir, device='cpu', max_length=1024):
    """Score (doc, claim) pairs using local MiniCheck-Flan-T5-Large weights (0=unsupported, 1=supported)."""
    import torch
    from transformers import AutoModelForSeq2SeqLM, AutoTokenizer

    tok = AutoTokenizer.from_pretrained(str(model_dir), local_files_only=True, trust_remote_code=False)
    model = AutoModelForSeq2SeqLM.from_pretrained(str(model_dir), local_files_only=True, trust_remote_code=False)
    model.to(device).eval()
    yes_id = tok.encode('1', add_special_tokens=False)[0]
    no_id = tok.encode('0', add_special_tokens=False)[0]
    scores = []
    with torch.inference_mode():
        for doc, claim in pairs:
            c_txt = str(claim)[:1500]
            c_ids = tok.encode(c_txt, add_special_tokens=False)
            budget = max(64, max_length - len(c_ids) - 16)
            d_ids = tok.encode(str(doc)[:6000], add_special_tokens=False)[:budget]
            prompt = f'predict: </s> {tok.decode(d_ids, skip_special_tokens=True)} </s> {c_txt}'
            inp = tok(prompt, return_tensors='pt', truncation=True, max_length=max_length).to(device)
            dec_in = torch.tensor([[model.config.decoder_start_token_id]], device=device)
            logits = model(**inp, decoder_input_ids=dec_in).logits[0, -1]
            probs = torch.softmax(torch.stack([logits[no_id], logits[yes_id]]), dim=0)
            scores.append(round(float(probs[1].item()), 4))
    return scores


def verify_notes(notes, model_dir=DEFAULT_MODEL_DIR, deps_lock=DEFAULT_DEPS_LOCK, device='cpu', threshold=THRESHOLD, scorer=None):
    """Verify note dicts [(quote, claim)] independently.

    Returns dict: {status: 'ok'|'skipped'|'error', threshold, flagged: [note_id...], scores: {'n1': float}, reason: str}
    """
    if not notes:
        return {'status': 'ok', 'backend': 'minicheck-ft5', 'threshold': threshold, 'flagged': [], 'scores': {}, 'reason': 'no notes'}
    pairs = [(n.get('quote', ''), n.get('claim', '')) for n in notes]
    if scorer is None:
        ok_h, why = verify_model_hashes(model_dir, deps_lock)
        if not ok_h:
            return {'status': 'error', 'backend': 'minicheck-ft5', 'threshold': threshold, 'flagged': [], 'scores': {}, 'reason': why}
        try:
            raw_scores = _default_hf_scorer(pairs, model_dir, device=device)
        except ImportError as e:
            alt = _find_ml_python()
            if alt and Path(alt).resolve() != Path(sys.executable).resolve():
                try:
                    proc = sp.run(
                        [alt, '-I', '-B', str(Path(__file__).resolve()), '--score-stdin', str(model_dir), device],
                        input=json.dumps(pairs), text=True, capture_output=True, timeout=300, check=True,
                    )
                    raw_scores = json.loads(proc.stdout)
                except Exception as sub_e:
                    return {'status': 'error', 'backend': 'minicheck-ft5', 'threshold': threshold, 'flagged': [], 'scores': {},
                            'reason': f'subprocess ({alt}) failed: {type(sub_e).__name__}: {str(sub_e)[:180]}'}
            else:
                return {'status': 'skipped', 'backend': 'minicheck-ft5', 'threshold': threshold, 'flagged': [], 'scores': {},
                        'reason': f'missing ML runtime ({e.name}); set MINICHECK_PYTHON to a venv with torch+transformers+sentencepiece'}
        except Exception as e:
            return {'status': 'error', 'backend': 'minicheck-ft5', 'threshold': threshold, 'flagged': [], 'scores': {},
                    'reason': f'{type(e).__name__}: {str(e)[:200]}'}
    else:
        raw_scores = list(scorer(pairs))
    if len(raw_scores) != len(notes):
        return {'status': 'error', 'backend': 'minicheck-ft5', 'threshold': threshold, 'flagged': [], 'scores': {},
                'reason': f'score count mismatch: got {len(raw_scores)} for {len(notes)} notes'}
    scores, flagged = {}, []
    for n, sc in zip(notes, raw_scores):
        sc_f = round(float(sc), 4)
        nid = f'n{n["id"]}'
        scores[nid] = sc_f
        if sc_f < threshold:
            flagged.append(nid)
    return {'status': 'ok', 'backend': 'minicheck-ft5', 'threshold': threshold, 'flagged': flagged, 'scores': scores, 'reason': ''}


if __name__ == '__main__' and len(sys.argv) >= 2 and sys.argv[1] == '--score-stdin':
    mdir = sys.argv[2] if len(sys.argv) >= 3 else str(DEFAULT_MODEL_DIR)
    dev = sys.argv[3] if len(sys.argv) >= 4 else 'cpu'
    pairs_in = json.loads(sys.stdin.read() or '[]')
    print(json.dumps(_default_hf_scorer(pairs_in, mdir, device=dev)))
