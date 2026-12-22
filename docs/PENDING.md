# Pending Work Inventory (`deepscout` + `cachyos-replica` + Local Qwen4)

> **Removed 2026-12-22** because no saved search used them: `engine/` and native tool calling, `--onion-liveness`, `--js-fallback`, `library.py` / `--use-library`. Entries below are history.

**Written:** 2026-12-20  
**Sources consolidated & verified against HEAD:**
- `deepscout` (`b18714c`): [upgrade-roadmap.md](file:///home/aman/deepscout/docs/upgrade-roadmap.md), [search-todo.md](file:///home/aman/deepscout/docs/search-todo.md), [search-v2-plan.md](file:///home/aman/deepscout/docs/search-v2-plan.md)
- `cachyos-replica` (`0ca2f71`): [ROADMAP.md](file:///home/aman/cachyos-replica/ROADMAP.md), [js-fetch-plan.md](file:///home/aman/cachyos-replica/docs/research/js-fetch-plan.md)

> [!NOTE]
> Several `[ ]` boxes in [upgrade-roadmap.md](file:///home/aman/deepscout/docs/upgrade-roadmap.md) and [search-todo.md](file:///home/aman/deepscout/docs/search-todo.md) are **already done** in git history and are excluded from the pending estimates below (listed at the end under [Already Done (Excluded from Estimates)](#already-done-excluded-from-estimates)).

---

## Time Summary

| Scope | Estimated Time | Rough Calendar |
|---|---|---|
| **A. Qwen4 & Relay Performance** | 3–5 h | ~0.5 day |
| **B. `deepscout` Harness & Engine Split** | 10–14 h | ~1.5–2 days |
| **C. Search Quality, Reading & Privacy** | 8–11 h | ~1–1.5 days |
| **D. Trust, Gate, Eval & CLI Polish** *(excl. NLI)* | 7–10 h | ~1–1.5 days |
| **Subtotal — Core Harness & Eval (A–D)** | **28–40 h** | **~3.5–5 focused days** |
| **E. `cachyos-replica` M6.4 & M6.5 (`1.1.0`)** | 14–24 h | ~2–3 days |
| **Subtotal — Core + M6.4/M6.5 (A–E)** | **42–64 h** | **~5.5–8 focused days** |
| **F. Optional (`js-fetch` VM, NLI/MiniCheck, abliterated A/B)** | 11–18 h | ~1.5–2.5 days |
| **Status as of 2026-12-20** | **Core, M6.4/M6.5, `js-fetch` Phases 1–4, live `hybrid`/`agent`/`deep`/`approve→build`, and MiroThinker bench complete. Only optional benchmarks & Aman's manual files (`blocklist.txt`, `answer_keys.json`) remain.** | |

**2026-12-20 audit:** four rounds on both repos; 11 findings fixed (gate.md injection, snapshot opt-out, llama-server flags, relay crash, layer GC, CI); `./lint.sh` in CI; cachy KVM regression 11/11.

*Estimates include implementation, unit/live tests, and benchmark wall-clock time. Multi-run benchmarks (S6/deep/Qwen A/B) are mostly waiting on Qwen4 and Tor.*

---

## A. Qwen4 & Relay Performance (3–5 h)

- [ ] **A/B benchmark `strata-qwen4-35b-a3b-custom-iq4-mtp.json` vs `UD-IQ3_XXS`** — tool/JSON validity, unsupported-note rate, tok/s (AC power, guarded). *(1–1.5 h)*
- [x] **Check Strata `0.1.77`/`0.1.78` inline `<tool_call>`-inside-`<think>` drop bug** — confirmed already fixed in `serve/frontend.py` (`#804`/`#4427`, buffers & rescues up to 32 KiB).
- [x] **Multiplex `cachyos-replica/m4/relay_guest.py`** + **fixed `GatedRelay._serve(rid=None)`** in `m5/cachy.py` (found & verified live in `live-hyb-20`: 80+ tok/s, 19 verified notes!). *(Remaining live step: benchmark Strata `--slots 2`.)*
- [x] **Task-specific LLM profiles** in `deepscout/scout.py` (`LLM_PROFILES`: `reasoning_effort="off"`, temp `0.0–0.1` for extraction/support/choose/verify; `0.2` + opt-in `thinking_effort` for `plan`/`gaps`/`report`; `agent_scout.py` wired through `_call_chat`). *(Tested in `tests/test_upgrades.py`.)*

## B. `deepscout` Harness & Engine Split (10–14 h)

- [x] **Investigated & fixed why earlier agent reruns saved 0 onion notes** — `live-agt-20` (13 notes, 0 refused, 15/15 JSON) revealed `a_open()` hid `Onion-Location` headers; fixed in `agent_scout.py:a_open()` (`56b5d5d`) and **verified live in `live-agt-21`** (`gate OK`, **12 verified notes** incl. **`1 onion`**, **0 refused**, `snapshot_verified: true` default-on, **`valid_turn_rate: 1.0` [18/18]**, `exit_ip: 185.129.61.9`, 172.8 s).
- [x] **Hybrid scout driver** (`HybridScout` in `deepscout/agent_scout.py`: script breadth → agent depth; `--driver hybrid` in `scout.py` & `research.py`; **verified live in `live-hyb-20`**: 19 notes incl. 4 official SecureDrop `.onion`, 185 s).
- [x] **Harness-neutral `deepscout/engine/` package** (`engine/tools.json`, `engine/core.py`, `engine/__init__.py`: unified JSON Schemas ordering `thought`/`evidence` first, matching `m4/relay.py`'s `'scout'` profile exactly — verified `RELAY CHECK: True None 9`; `ResearchEngine` round-trip tested; JSON-action adapter + `dossier_version=2` in `run.json` & `gate.py`).
- [x] **Live-tested `deep` mode (`live-deep-20`)** — 4 rounds, 53 pages, `gate OK`, **196 verified notes** (**`130 web`**, **`66 onion`**) across **43 independent sites**, **0 refused**, `snapshot_verified: true` (**623 KB** `snapshots.jsonl`), **`mirrors_skipped: 32`**, **`archived_pages: 3`**, `multi_source_notes: 25`, `stale_pages: 14`, ~10% unsupported rate, `exit_ip: 185.220.101.63`, **906.6 s** *(model 542.4 s, net 149.2 s, 15.52 MB)*.

## C. Search Quality, Reading & Privacy (8–11 h)

- [x] **Drop plaintext clear-web `http://` fallback over Tor** in `deepscout/scout.py:load()` (fails closed to HTTPS only; relies on Wayback CDX). *(Tested in `tests/test_upgrades.py`.)*
- [~] **Multi-phrasing query expansion + local-language queries** — added `detect_lang()` fallback (en/fa/ar/ru/zh/de/fr/es), original-language quote + EN `translation` prompt/storage in `scout.py`, `agent_scout.py`, and `gate.py` *(multi-phrasing expansion prompts already live; live non-English benchmark pending)*.
- [x] **Long-page chunk summarization** in `deepscout/scout.py:read()` (second slice over unseen chunks when `len(text) > 1.5 * PAGE_CHARS`, tested in `tests/test_upgrades.py`).
- [x] **Flag stale pages in `gate.md`** using `published`/`archive_date` metadata (`STALE_YEARS=2`, `stale_pages` in `gate.json`, `[old: YYYY-MM-DD]` in `gate.md`, tested in `tests/test_upgrades.py`).
- [x] **Log exit IP (Tor/WARP) once per run** (`record_exit_ip()` in `scout.py`, enabled in `research.py`, shown in `gate.md`; tested in `tests/test_upgrades.py`).
- [x] **Onion liveness pre-check** (`probe_onion_liveness()` in `scout.py`, opt-in `--onion-liveness` in `research.py`; tested in `tests/test_upgrades.py`).
- [x] **Stop-list (`blocked()`) review with test phrases** (benign cybersecurity/journalism false-positive & explicit indicator checks added in `tests/test_upgrades.py`).
- [x] **Job transcript/page-list retention cleanup** (`prune_jobs()` + `cachy-research prune --days N [--dry-run]` in `research.py`; tested in `tests/test_upgrades.py`).
- [x] **Engine plug-in template & short guide** (`engines/TEMPLATE.md`, `engines/_template/engine.toml.example`). *(Ahmia hidden form token caching optional — needs live Tor test.)*
- [x] **Verify SearXNG VM uses tuned `searxng/settings.yml`** — active in all live runs (`s6-v2` 78% short, `live-hyb-20`, `live-agt-20`, `live-agt-21`, `live-deep-20`).

## D. Trust, Gate, Eval & CLI Polish (7–10 h)

- [x] **MiroThinker-v1.5-30B + `llama-server b13526` CUDA 13.5** (`Qwen3-30B-A3B-Thinking-2507` MoE, 256K ctx): downloaded `15.24 GiB` GGUF (`sha256: f99b1cf7...`) to `/mnt/shared/AI/models/mirothinker-v1.5-30b/`, `llama-server` at `/mnt/shared/AI/tools/llama-b13526/`, launcher [run-mirothinker.sh](file:///mnt/shared/AI/models/run-mirothinker.sh) tuned to `--n-cpu-moe 36` (**6.4 GiB VRAM, `27.1 tok/s` at 13K ctx / `40.8 tok/s` short, `98.9%` KV reuse**). Opt-in `CACHY_ALLOW_LLAMA_SERVER=1` gate wired in `m4/engine_gate.py` & `m4/relay.py`. Confirmed Strata `0.1.78` does **not** support `qwen3moe`. Note: `live-miro-20` (`agent` mode, `18/18` valid JSON) emitted two JSON objects per turn (`open` + `note`), so `first_json()` dropped `note` actions — re-test in `script`/`hybrid` mode or add multi-JSON guard if comparing quality later.
- [x] **Flip `export_snapshots` on by default (capped at 20 MiB)** — enabled by default in `deepscout/research.py` (`--no-export-snapshots` to opt out); verified live (`snapshot_verified: true`, 0 false refusals in `live-agt-20`).
- [x] **Upgrade `eval/score.py`** (`quality_metrics()`: `unsupported_rate`, `unique_onion_pages`, `unique_onion_notes`, `multi_source_notes`, `citation_faithfulness`, `valid_turn_rate`) + **manual review scoring sheet** (`eval/review_sheet.py`, Markdown & CSV; tested in `tests/test_upgrades.py`).
- [x] **Hybrid scout live Tor run (`live-hyb-20`)**: `gate OK`, **19 verified notes** (`15 web`, `4 onion` — official SecureDrop onion!), `snapshot_verified: true`, `exit_ip: 192.42.116.63`, `dossier_version: 2`, `stale_pages` flagged (`securedrop.org` `2021-01-01`), **185 s** total. Also fixed `snapshots.jsonl` export in `scout.py:write()` to use full SQLite `pages.body` so quotes crossing chunk boundaries never false-fail.
- [x] **Scored `s6-v2-fixed-20261219`** (`q01–q08`): `plain` **53%** (20/38, `faith=0.70`), **`short` 78%** (25/32, **13 unique onion pages**, `unsup=0.16`, `faith=0.74`, 0 refused — up from `46%` → `61%` → `78%`).
- [x] **Live-tested full `approve → build → no-network Pi` flow** (`builder-live-hyb-20`: booted in **4.94 s**, `/workspace/dossier/` has 19 notes + inert `report.md`, `/sys/class/net` = `lo` only, `node v26.15.0`, destroyed cleanly afterward).
- [x] **CLI & docs polish** — progress timestamps during `cachy-research run`, colored `cachy-research show NAME`, `--export-snapshots` + `snapshots.jsonl` in `EXPORTS` in `research.py`; ADR 0013 (`cachyos-replica/docs/decisions/0013-scouts-and-gate.md`) + `CHANGELOG.md` & `ROADMAP.md` updated.

## E. `cachyos-replica` Milestones M6.4 & M6.5 (14–24 h)

- [x] **M6.4 — Configuration policy and secret scanner** (`m6/policy.py`: 5-class `/etc` classification, declarative generators with zero host strings, `pacman.conf`/`makepkg.conf` sanitizers, reject-not-redact secret scanner). *(Tested in `m6/tests/test_m64_m65.py` — 26/26 PASS.)*
- [x] **M6.5 — Content-addressed layers, incremental generation, `layers =` in `cachy` (target release `1.1.0`)** (`m6/layers.py`, `m5/cachy.py` manifest validation + SHA-256 verification + `serial=layer-1..layer-8`, and `m5/init.c` `layer-N` overlayfs stacking compile-checked statically with zero errors). *(Tested in `m6/tests/test_m64_m65.py`.)*

## F. Optional / Approval-Gated Projects (11–18 h)

- [x] **Host-orchestrated sibling `js-fetch` VM** ([js-fetch-plan.md](file:///home/aman/cachyos-replica/docs/research/js-fetch-plan.md), Lightpanda `1.0.10` — Phases 1–4 complete & live-verified):
  - [x] Phase 1: `net/jsfetch.py` orchestrator + mock guest responder + framed-export validator + hidden-node prompt-injection sanitizer + `net/test_jsfetch.py` (12/12 PASS, zero downloads).
  - [x] Phase 2: downloaded Lightpanda `1.0.10` (`74.3M`, SHA-256 pinned in `deps/deps.lock`) to `/mnt/shared/AI/vm/deepscout-deps/lightpanda/`, built `104M` read-only ext4 image `/mnt/shared/AI/vm/cachy-m3/lp-1.0.10/lp-1.0.10.img` (`e2fsck` clean), registered in `trust/base-images.json` (re-locked `0444`).
  - [x] Phase 3: live KVM isolation & Lightpanda acceptance test (`jsf-test-1`, `network = "tor"`, `model = false`, `services = []`, boot 9.57 s): `ISO_RELAY_8095: PASS_UNREACHABLE`, `ISO_SEARXNG: 502`, `ISO_META: 403`, `ISO_LAN: 403`, `ISO_LOOP22: Connection refused`, `LP_JS_RENDER: PASS`, `STRIP_HIDDEN: PASS`, `LP_DOS_ABORT: PASS (3.57 s)`.
  - [x] Phase 4: wired opt-in `--js-fallback {on,off}` (default `off`) in `deepscout/research.py`.
- [ ] **Upgrade contradiction/negation checks to NLI/MiniCheck** (rule-based version already exists in `gate.py`). *(2–3 h)*
- [ ] **Compare normal vs abliterated Qwen model** on the same test questions. *(1–2 h)*

## G. Deferred / Needs Aman's Input or Approval

Your direct input (not counted in engineering hours above):
- [ ] Fill in `deepscout/blocklist.txt` (intentionally empty).
- [ ] Review/finalize draft `deepscout/eval/answer_keys.json`.
- [ ] Decisions / approvals:
  - [x] Snapshot export cap for `snapshots.jsonl` on by default (20 MiB cap, `--no-export-snapshots` to opt out)
  - [x] Drop plaintext clear-web `http://` fallback over Tor (rely on Wayback CDX)
  - [ ] Clear-web pages that block Tor: allow over WARP inside Tor session? *(violates ADR 0012; default is keep strict separation)*
  - [x] Lightpanda download for `js-fetch` Phase 2 (`1.0.10`, `lp-1.0.10.img` registered & live-verified)
  - [ ] Run Qwen4 `custom-iq4-mtp` vs `UD-IQ3_XXS` A/B test
  - [ ] Long-term deferred `cachyos-replica` items: 119K-token relay benchmark retry, GPU passthrough, cloud agent credentials, foreign/AUR packages / dotfiles / allowlist network mode

---

## Already Done (Excluded from Estimates)

Verified in git commits (`b18714c` / `1a9ac37` / `3d4e4e4` in `deepscout`; `0ca2f71` / `8811149` / `fe759b8` in `cachyos-replica`):
- `m4/relay.py`: `TOOL_PROFILES` (`pi` default, `scout` research tools without exec) and `reasoning_effort` `off`/`xhigh` (`fe759b8`).
- `net/netproxy.py`: per-host Tor `IsolateSOCKSAuth` circuit isolation (`fe759b8`).
- `net/net_guest.py`: serialized `OPEN` frame send under lock (`0ca2f71`).
- `bge-m3-int8.img`: built, registered in `trust/base-images.json`, attached by default in `research.py`, capped to top 24 (`1a9ac37`, `b18714c`).
- `pypdfium2` 5.15.2 PDF extraction + status string fix (`3d4e4e4`, `b18714c`).
- Live FTS5 passage index, adaptive rollover, SimHash mirror collapse, `canon_url` dedupe, domain diversity, auto `pageno=2`, RRF + tier ranking, `Onion-Location`, publication date extraction, `save_state()`, ESR 140 UA, `first_json()`, full-page `blocked()` scan (`3d4e4e4`).
- `agent_scout.py`: append-only `observe()`, inline claim verification in `a_note()`, main-content-first `L#` links, `track` checklist, worked examples (`3d4e4e4`).
- `gate.py`: opt-in `snapshots.jsonl` quote re-verification, mirror-aware `cross_check()`, `find_contradictions()`, negation check (`3d4e4e4`).
- `library.py` (FTS5 over approved dossiers) and `eval/replay_bench.py` (`3d4e4e4`).
- `engines/`: Danex, Torgol, SecureDrop directory API, Wikipedia API (disabled by default due to HTTP 429 on generic UA; covered by SearXNG over WARP), `searxng/settings.yml` tuned from WARP audit (`3d4e4e4`, `b18714c`).
- S6 40-run Search+ re-benchmark (`plain` 49%, `short` 61%, 85 onion notes, 7 rejected quotes, 0 refused).
