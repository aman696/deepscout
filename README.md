# deepscout

Private deep-search engine for Aman's agent VMs: surface web (SearXNG over WARP) and onion sites (Tor), with
every note checked against a word-for-word quote and every run re-checked on the host before anything uses it.

Used by [cachyos-replica](https://github.com/aman696/cachyos-replica) as a git submodule at `search/`, and meant to
become the search part of Aman's own agent harness.

Next agent: start with [HANDOFF.md](HANDOFF.md).

## Parts

| File | What it does |
|---|---|
| `scout.py` | script scout: plan, search, read, note (with quotes), check support, find gaps, report |
| `agent_scout.py` | agent scout: the model picks every step (search / open / more / note / finish), no execution power; `HybridScout` = script breadth, then agent depth |
| `engine/` | harness-neutral tool schemas and JSON-action adapter (`engine/tools.json`, `engine/core.py`) for other harnesses |
| `engines.py`, `engines/` | engine plug-ins: one folder per engine with `engine.toml` + `parse.py` |
| `gate.py` | host-side check of a run: schema, caps, quotes re-checked against page snapshots, stop-list, block-list; treats run.json as untrusted; makes reports inert |
| `extras.py`, `deps/deps.lock` | page cleaner (trafilatura) + reranker (MiniLM-L-6 ONNX), hash-checked, unpacked inside the scout VM; files live in `/mnt/shared/AI/vm/deepscout-deps` |
| `sources.toml` | source-quality lists for the gate (official / outlet / ngo / project / blog) |
| `blocklist.txt` | Aman's own block patterns (`[category] regex` per line); the child-abuse list in `scout.py` is fixed |
| `research.py` | cachy integration (`cachy-research run / show / approve / build / prune`): scout VM, gate, approval, no-network builder VM |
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

    python3 -I -B tests/test_search.py     # 171 checks
    python3 -I -B tests/test_upgrades.py   # 32 checks
    ./lint.sh                              # ruff (pyflakes) + shellcheck; needs both on PATH

All three run in CI.

The tests need Python 3.11+ only, no other packages. `research.py` needs cachyos-replica around it (set `CACHY_REPO` if deepscout is
not checked out at `cachyos-replica/search`).

Not licensed for public use; private repository.
