# deepscout handoff

Written 2026-12-19 by Claude for the next agent; files, safety layers, measurements and next steps updated 2026-12-20. The whole-project handoff (machine, rules, Aman, VMs, network) is
`docs/HANDOFF.md` in **cachyos-replica**; read that first. This file covers the search engine only.

## What it is and why

A research engine for privacy and journalism questions: it searches the surface web and Tor onion sites, reads pages,
and keeps only **notes whose quote is copied word for word from the page**. It runs inside a disposable scout VM with
no execution power. Everything it brings back is re-checked on the host by `gate.py` before anyone uses it.

Pi is only the current harness. Aman will build **his own harness** and put this engine inside it, which is why the
engine lives in its own repo and should stay harness-independent (see `docs/search-v2-plan.md`).

## The pipeline

```
cachy-research run NAME "question"            (research.py, on the host)
  1. stage scout files + engines + blocklist.txt (+ hash-checked extras) → new scout VM (network tor or internet)
  2. inside the VM: scout.py (script driver), agent_scout.py (agent driver) or HybridScout (script breadth → agent depth)
       plan queries → search ALL engines of a kind in parallel → filter (stop-list + block-list) → rank
       (reranker or word overlap) → Qwen picks pages → download ahead (3 in parallel) → clean text (trafilatura)
       → Qwen writes notes with exact quotes → quote must be on the page → second check: quote supports claim
       → gaps → more rounds (deep) → report citing [nX]
  3. export dossier/searches/pages/report/run/transcript/snapshots → VM stopped + destroyed (also on SIGTERM/SIGHUP)
  4. gate.py on the host: required files, schema, caps, text checks, quote re-check against snapshots, stop/block-list,
     inert Markdown, report check, source tags, cross-site confirmation → gate.md for Aman (`cachy-research show NAME`)
cachy-research approve NAME   → Aman, after reading gate.md
```

Script driver: the program decides each step, Qwen answers small JSON questions. Agent driver: Qwen picks every
action (`search/open/more/note/finish`); it can only open result/link ids it was shown (R#/L#), never a raw URL.

Profiles (`scout.py PROFILES`): plain = 1 web query, 2 pages; short = 1 web + 1 onion query, 4 pages;
deep = 4 rounds, 12 web + 8 onion queries, 60 pages, 45 min.

## Files

| File | Role |
|---|---|
| `scout.py` | entry point in the VM; `Scout` = budget, state, loop, built from the mixins below; re-exports names used as `S.*` |
| `webfetch.py` | `FetchMixin`: GET with caps, `NoDowngrade` redirects, prefetch, Wayback, exit IP; `BudgetSpent` |
| `engine_search.py` | `SearchMixin`: engines in parallel, health counters, merging, reranking |
| `pageload.py` | `LoadMixin`: one result → one accepted page (stop-list, cleaner, mirror check, Onion-Location) |
| `passages.py` | `PassageMixin`: in-memory FTS5 index, `top_passages()` |
| `model_chat.py` | `ChatMixin`: `ask()` over the relay, `LLM_PROFILES`, model name (`SCOUT_MODEL`), JSON parsing |
| `scout_steps.py` | `StepsMixin`: the prompts (plan, choose, notes, support, gaps, report) |
| `scout_output.py` | `OutputMixin`: the files exported to the gate |
| `agent_scout.py` | agent scout (subclass): system prompt, turn, step loop, batched note check; `HybridScout` |
| `agent_actions.py`, `agent_context.py` | the agent's actions (`do()`, `a_*`); what its model sees between turns |
| `pagetext.py`, `ranking.py` | text cleaning, `norm()`, SimHash, chunks; canonical URLs, tiers, dedupe, `rank()` |
| `stoplist.py` | **security**: stop-list `ABUSE`, `BLOCKLIST` (only instance; tests patch it here), `blocked()` |
| `engines.py` + `engines/<name>/` | plug-ins: `engine.toml` (strict keys) + `parse.py` returning title/url/snippet/label[/seen] |
| `extras.py` | unpacks hash-checked wheels in the VM; trafilatura cleaner; ONNX reranker |
| `gate.py` | host-side gate: reads each exported file, `gate()`; uses the **host** copy of `stoplist.py` |
| `gate_checks.py`, `gate_review.py`, `gate_render.py` | record checks (schema, characters, secrets); source tags, cross-checks, report check, stale pages; gate.md and escaping |
| `research.py` | cachy integration (`CACHY_REPO` env if not at `cachyos-replica/search`). **A new scout module must be added to `SCOUT_FILES`**, or it is missing in the VM |
| `blocklist.txt` | **empty on purpose: Aman writes it.** `[category] regex` per line; bad line = run stops |
| `sources.toml` | source-quality lists (official/outlet/ngo/project/blog) |
| `deps/deps.lock` | SHA-256 of every extra file; files themselves in `/mnt/shared/AI/vm/deepscout-deps` |
| `eval/questions.json`, `eval/answer_keys.json`, `eval/score.py` | 20 questions; DRAFT answer keys; coverage scorer |
| `bench_s6.py` | evaluation runner (plain/short × N questions, resumable) |
| `searxng/` | SearXNG VM install/start (it runs on WARP; the scout reaches it as `searxng.cachy:80`) |
| `tests/test_search.py` | runs `search_*_tests.py`: 174 checks, no network, no VM; `python3 -I -B tests/test_search.py`. `search_staging_tests.py` runs the scout from exactly the staged files |
| `tests/test_upgrades.py` | 71 checks for the Search+ upgrades, gate hardening, paths and engine health |
| `tests/test_redteam.py` | 16 checks: hostile exports, and every way the MiniCheck verifier can fail |
| `lint.sh` | ruff (pyflakes, and syntax newer than Python 3.11) + shellcheck; runs in CI with the test files, on Python 3.11 and 3.14 |

## Engines

| Engine | Kind | Filters abuse itself | Notes |
|---|---|---|---|
| searxng | web (own VM, WARP) | n/a | |
| ahmia | onion | yes | hidden one-time form token (`prepare`); results unseen for 7+ days dropped (`max_age_days`) |
| vormweb | onion | yes | `risky` skipped, `warning` marked |
| tor66 | onion | no | best of the new three (real SecureDrop results) |
| onionland | onion | no | ads (`sponsored-text`) skipped |
| excavator | onion | no | click-through links need **session cookies** (`session_cookies = true`, own host only, one run); redirect followed to the real address |

Per-engine health: `run.json` has `engine_health`, `{engine: {ok, timeout, http_err, parse_err}}`, one count per request
(start probe and page 2 included). `gate.py` keeps only its own engine names, those four keys and whole numbers up to
10,000, and shows one `engines: …` line in gate.md; `cachy-research run` prints the same line on stderr.

Checked and rejected 2026-12-19: Torch (blank/clone addresses, spam results), Haystak (no results without JS),
TorDex (now a directory), DuckDuckGo/Brave onions (clear-web results only). Addresses were verified live from a Tor
VM; many lists online are full of clones.

## Safety layers (do not weaken)

1. Fixed child-abuse stop-list `ABUSE` in stoplist.py (not configurable) + Aman's `blocklist.txt`: applied to queries
   (never sent), results (dropped before the model), pages (dropped, site blocked for the run), agent link labels,
   and again on the host in the gate (notes and report).
2. The scout VM is untrusted: the gate requires `dossier.jsonl`, `run.json` and `snapshots.jsonl`; re-checks schema,
   sizes, control chars, base64 blobs, binaries, secrets; re-checks every quote against the exported page snapshot;
   treats run.json as untrusted text; makes gate.md and the report inert (no images, HTML, links, bare URLs, control,
   C1 or bidi characters; right-to-left marks U+200E/U+200F are allowed in notes and stripped only when shown).
3. Fetching: http(s) only, text types only, 2 MiB page cap, https→http downgrade redirects refused, clear-web http
   over Tor tried as https first, budget caps (time, MB, pages, queries).
4. Extras only from `deps.lock`-matching files; a mismatch stops the run.

## Measured so far

- S6, 40 runs (abliterated 35B, script, 2 onion engines): plain 6.6 notes/run, 45 s median; short 9.6 notes/run,
  72 onion notes, 76 s median; 0 notes refused by the gate. ~25 output tokens per wall-second (about a third of a run
  is Qwen; the rest is network). Answer-key coverage: **plain 49%, short 46%** (baseline).
- Parallel engines over Tor: 16.8 s → 2.4 s ("securedrop", 5 engines).
- Reranker in the VM: loads in 0.2 s, 53 results in 0.84 s. Wheels unpack in 0.6 s.
- Search+ re-run (2026-12-20, 40 runs): answer-key coverage **plain 49%, short 61%** (+15 points), 11.1 notes/run,
  0 refused. Live 2026-12-20: `live-deep-20` 196 notes (66 onion, 43 sites, 0 refused, 907 s); `live-hyb-20`
  19 notes; `live-agt-21` 12 notes, 18/18 valid JSON; builder step (approve → build → no-network Pi) works.

## Decisions and reasons

- Separate repo (public since 2026-12-22), submodule in cachy (2026-12-19): it is its own project; cachy's CI skips its tests because
  it cannot read a second private repo without a token (on purpose: no tokens).
- Block-list empty: Aman writes it. Do not fill it in yourself.
- Cleaner used only when it keeps ≥30% of a page's text: trafilatura dropped the SecureDrop directory's list.
- Cross-site confirmation needs the same key words **and** the same names/numbers: otherwise "Guardian runs X"
  wrongly confirmed "ProPublica runs X".
- bge-reranker-v2-m3 (561 MB, multilingual) is downloaded but not used: over cachy's 64 MiB per-file import cap,
  which stays. It needs its own read-only disk image.
- Pinned `regex==2026.12.10` (the newest was released that day) and `tokenizers==0.23.3` (1.0 changed its API).

## Gotchas

- Tests pin `engines.NOW` (Ahmia freshness) to 2026-12-02 so they don't break as the date moves.
- `scout.Scout(..., extras=…)` takes a fake in tests; without `deps/wheels` the real one reports "not imported".
- `AgentScout` already uses `self.pending` (its note list); the prefetch dict is `self.inflight`.
- In zsh, unquoted `$VAR` does not split into words; use bash for download loops.
- Live probes: use a throwaway VM (`CACHY_HOME=/mnt/shared/AI/vm/cachy-test/nettest`, `network = "tor"`), base64 or
  import the script, then stop + destroy. Use benign queries (e.g. "securedrop").

## Next

Pending work with sizes: `docs/PENDING.md` (consolidated 2026-12-20; most of `docs/search-todo.md` is done). Needs
Aman: block-list, answer-key review, WARP fetches inside Tor sessions.
Optional (heavy, ask first): live non-English run, Strata quant A/B, MiroThinker in `script`/`hybrid` mode.
