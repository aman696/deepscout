# deepscout

Deep-search engine for Aman's agent VMs: surface web (SearXNG over WARP) and onion sites (Tor), with
every note checked against a word-for-word quote and every run re-checked on the host before anything uses it.

Used by [cachyos-replica](https://github.com/aman696/cachyos-replica) as a git submodule at `search/`, and meant to
become the search part of Aman's own agent harness.

Next agent: start with [HANDOFF.md](HANDOFF.md).

## Parts

| File | What it does |
|---|---|
| `scout.py` | entry point in the VM and the script scout: budget, state, the loop. Its parts: `webfetch.py` (fetching, redirects, Wayback), `engine_search.py` (engines in parallel, reranking), `pageload.py` (result → accepted page), `passages.py` (page index), `model_chat.py` (Qwen over the relay), `scout_steps.py` (plan, choose, note, support, gaps, report), `scout_output.py` (files for the gate) |
| `agent_scout.py` | agent scout: the model picks every step, no execution power; `HybridScout` = script breadth, then agent depth. Its parts: `agent_actions.py` (search / open / more / note ...), `agent_context.py` (status footer, loop warnings, shortening) |
| `pagetext.py`, `ranking.py` | cleaning and comparing page text; URLs, source tiers, dedupe, first ranking |
| `stoplist.py` | fixed child-abuse stop-list + `blocklist.txt`; used by the scout and again by the gate |
| `engines.py`, `engines/` | engine plug-ins: one folder per engine with `engine.toml` + `parse.py` |
| `gate.py` | host-side check of a run: schema, caps, quotes re-checked against page snapshots, stop-list, block-list; treats run.json as untrusted; makes reports inert. Its parts: `gate_checks.py` (is a record acceptable), `gate_review.py` (source tags, cross-checks, report check), `gate_render.py` (gate.md, escaping) |
| `extras.py`, `deps/deps.lock` | page cleaner (trafilatura) + reranker (MiniLM-L-6 ONNX), hash-checked, unpacked inside the scout VM; files live in `/mnt/shared/AI/vm/deepscout-deps` |
| `sources.toml` | source-quality lists for the gate (official / outlet / ngo / project / blog) |
| `blocklist.txt` | Aman's own block patterns (`[category] regex` per line); the child-abuse list in `stoplist.py` is fixed |
| `research.py` | cachy integration (`cachy-research run / show / approve / prune`): scout VM, gate, approval |
| `bench_s6.py`, `eval/` | evaluation runs over the 40 questions; `eval/answer_keys.json` + `eval/score.py` measure coverage of known facts |
| `searxng/` | install and start scripts for the SearXNG VM |
| `docs/` | pending work (`PENDING.md`), upgrade roadmap, to-do list, v2 plan, benchmarks |

## Engines

| Engine | Kind | Filters abuse itself |
|---|---|---|
| searxng | surface web (own VM, WARP) | n/a |
| ahmia | onion | yes (results not seen alive in 7 days are dropped) |
| vormweb | onion | yes (risky sites skipped) |
| tor66 | onion | no |
| onionland | onion | no (ads skipped) |
| excavator | onion | no (session cookies, redirect followed) |

## Tests

    python3 -I -B tests/test_search.py     # 174 checks (in tests/search_*_tests.py)
    python3 -I -B tests/test_upgrades.py   # 71 checks
    python3 -I -B tests/test_redteam.py    # 16 checks
    ./lint.sh                              # ruff (pyflakes, syntax newer than Python 3.11) + shellcheck; needs both on PATH

All four run in CI, on Python 3.11 and 3.14.

The tests need Python 3.11+ only, no other packages. `research.py` needs cachyos-replica around it (set `CACHY_REPO` if deepscout is
not checked out at `cachyos-replica/search`).

License: [MIT](LICENSE).
