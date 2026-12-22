# Adding a New Search Engine Plug-in

Every engine lives in its own folder under `engines/<name>/` and requires **two files**:
1. `engine.toml` — declarative manifest (validated by `engines.py`)
2. `parse.py` — defines `parse(html_or_json) -> list[dict]` (no network calls, no subprocesses)

## Required Keys in `engine.toml`

```toml
name = "myengine"           # must match folder name
kind = "onion"              # "web" or "onion"
network = "tor"             # "tor" (onion engines) or "both" (service/API available in both modes)
search_url = "http://example.onion/search?q={q}"   # must include {q}, http(s) only
```

## Optional Keys

- `enabled = true` (default `true`; set `false` to keep shipped but disabled)
- `filtered = false` (whether upstream filters abuse content; `stoplist.py` always applies local `blocklist.txt` + `ABUSE` regex regardless)
- `label = "verified"` (default `""`; e.g., SecureDrop directory)
- `max_age_days = 7` (skip results whose `last_seen` is older than N days)
- `session_cookies = false` (keep `false` unless an engine requires a CSRF/form cookie)
- `static = false` (set `true` for a static JSON directory fetched once with zero query leak)
- `supports_params = ["categories", "language", "pageno", "time_range"]` (subset forwarded to `search_url`)

## Contract for `parse.py`

Return a list of dicts with:
- `url` (required, `http://` or `https://`)
- `title` (required, plain text)
- `snippet` (optional, plain text)
- `label` (optional, e.g. `"verified"` or `"warning"`)
- `last_seen` (optional, ISO date `YYYY-MM-DD` for `max_age_days`)

## Checklist Before Enabling

1. Verify over live Tor/WARP that the engine returns real results without JS/CAPTCHA.
2. Check for phishing/market/abuse ad spam and confirm `filtered` is set honestly.
3. Add a fixture-based parser test to `tests/search_engine_tests.py` and run `python3 tests/test_search.py`.
