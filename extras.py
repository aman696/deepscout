"""Optional extras for the scout. They are used only when research.py has checked their hashes against deps/deps.lock
and imported them into the scout VM (deps/wheels/*.whl, deps/models/<name>/):

- trafilatura: keeps a page's main text and drops menus, footers and cookie banners before Qwen reads it;
- a small ONNX cross-encoder (ms-marco-MiniLM-L-6, int8) that re-ranks search results against the question.

Without them the scout uses its built-in text extraction and word-overlap ranking; run.json records which was used.
Wheels are unpacked (never installed, no setup code runs) into a private folder that is put on sys.path.
"""
import os, sys, time, zipfile
from pathlib import Path


class Extras:
    def __init__(self, folder, site=None):
        self.folder = Path(folder); self.status = {}; self.trafilatura = None; self.rr = None; self.pdf = None
        wheels = sorted((self.folder / 'wheels').glob('*.whl')) if (self.folder / 'wheels').is_dir() else []
        if not wheels: self.status['extras'] = 'not imported'; return
        site = Path(site or os.environ.get('DEEPSCOUT_SITE', '/tmp/deepscout-site')).resolve()
        t = time.monotonic()
        try:
            site.mkdir(parents=True, exist_ok=True)
            for w in wheels:
                with zipfile.ZipFile(w) as z:
                    for m in z.infolist():                       # no absolute paths or ../ escapes
                        if not str((site / m.filename).resolve()).startswith(str(site) + os.sep): raise ValueError(f'{w.name}: path outside the folder')
                    z.extractall(site)
            sys.path.insert(0, str(site))
        except Exception as x:
            self.status['extras'] = f'failed: {x.__class__.__name__}: {str(x)[:200]}'; return
        self.status['extras'] = f'{len(wheels)} wheels unpacked in {time.monotonic() - t:.1f} s'
        try:
            import trafilatura
            self.trafilatura = trafilatura; self.status['cleaner'] = 'trafilatura ' + getattr(trafilatura, '__version__', '?')
        except Exception as x: self.status['cleaner'] = f'failed: {x.__class__.__name__}: {str(x)[:200]}'
        try:
            import pypdfium2
            self.pdf = pypdfium2
            info = getattr(getattr(pypdfium2, 'version', None), 'PYPDFIUM_INFO', '?')
            self.status['pdf'] = f'pypdfium2 {info}'
        except Exception as x:
            self.status['pdf'] = f'failed: {x.__class__.__name__}: {str(x)[:160]}'
        # Prefer an explicitly mounted multilingual reranker disk image (e.g. bge-m3-int8.img) when present.
        ext_model = Path(os.environ['DEEPSCOUT_MODEL_DIR']) if os.environ.get('DEEPSCOUT_MODEL_DIR') else None
        models = self.folder / 'models'
        if ext_model and (ext_model / 'model_int8.onnx').is_file():
            model = ext_model
        else:
            model = next((d for d in sorted(models.iterdir()) if (d / 'model_int8.onnx').is_file()), None) if models.is_dir() else None
        if model is None: self.status['reranker'] = 'none'; return
        try:
            t = time.monotonic(); self.rr = Reranker(model)
            self.status['reranker'] = f'{model.name} (loaded in {time.monotonic() - t:.1f} s)'
        except Exception as x: self.status['reranker'] = f'failed: {x.__class__.__name__}: {str(x)[:200]}'

    def clean(self, html, url=None):
        """Main text of an HTML page, or None (then the scout keeps its own extraction)."""
        if not self.trafilatura: return None
        try:
            return self.trafilatura.extract(html, url=url, favor_recall=True, include_comments=False, include_tables=True,
                                            include_links=False, include_images=False, deduplicate=True)
        except Exception: return None

    def extract_pdf(self, data, max_pages=30, max_chars=80000):
        """Extract plain text from raw PDF bytes using pypdfium2 (CPU only, capped), or None."""
        if not self.pdf or not data: return None
        doc = None
        try:
            doc = self.pdf.PdfDocument(data)
            parts, total = [], 0
            for i in range(min(len(doc), max_pages)):
                page = doc[i]
                tp = page.get_textpage()
                txt = (tp.get_text_range() or '').strip()
                tp.close(); page.close()
                if txt:
                    parts.append(txt); total += len(txt)
                    if total >= max_chars: break
            return '\n\n'.join(parts)[:max_chars] if parts else None
        except Exception:
            return None
        finally:
            if doc is not None:
                try: doc.close()
                except Exception: pass

    def extract_meta(self, html, url=None):
        """Extract main text + {date, author, language, title} via trafilatura (JSON output), or None."""
        if not self.trafilatura: return None
        try:
            import json
            raw = self.trafilatura.extract(html, url=url, favor_recall=True, include_comments=False, include_tables=True,
                                           include_links=False, include_images=False, deduplicate=True,
                                           output_format='json', with_metadata=True)
            if not raw: return None
            d = json.loads(raw)
            return dict(text=d.get('text') or '', date=d.get('date') or '', author=d.get('author') or '',
                        lang=d.get('language') or '', title=d.get('title') or '')
        except Exception: return None


class Reranker:
    """Cross-encoder: one relevance score per (query, text) pair. CPU only, 2 threads (the scout VM has 2 vCPUs)."""
    def __init__(self, folder, max_len=256):
        import numpy as np, onnxruntime as ort
        from tokenizers import Tokenizer
        so = ort.SessionOptions(); so.intra_op_num_threads = 2; so.inter_op_num_threads = 1
        self.np = np
        self.sess = ort.InferenceSession(str(Path(folder) / 'model_int8.onnx'), so, providers=['CPUExecutionProvider'])
        self.inputs = {i.name for i in self.sess.get_inputs()}
        self.tok = Tokenizer.from_file(str(Path(folder) / 'tokenizer.json'))
        self.tok.enable_truncation(max_len); self.tok.enable_padding()

    def score(self, query, texts, batch=16):
        np, out = self.np, []
        for i in range(0, len(texts), batch):
            enc = self.tok.encode_batch([(query, t) for t in texts[i:i + batch]])
            feed = {'input_ids': np.array([e.ids for e in enc], dtype=np.int64),
                    'attention_mask': np.array([e.attention_mask for e in enc], dtype=np.int64)}
            if 'token_type_ids' in self.inputs: feed['token_type_ids'] = np.array([e.type_ids for e in enc], dtype=np.int64)
            logits = self.sess.run(None, feed)[0]
            out += [float(x) for x in logits.reshape(len(enc), -1)[:, 0]]
        return out
