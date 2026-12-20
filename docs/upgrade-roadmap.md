# Upgrade Roadmap: `deepscout` + `cachyos-replica` + Local Qwen4

Written: 2026-12-19  
Goal: A surface-web + dark-web research harness that finds high-signal, verified evidence reliably while local **Qwen4-35B-A3B** executes fast and predictably inside strict KVM isolation.

Baseline reference (before Search+, `docs/benchmarks/s6-full-abl/`):
- `plain` (script, 20 runs): 6.6 notes/run, 0 onion, 44.9 s median, **49% (48/98)** draft answer-key coverage
- `short` (script, 20 runs): 9.6 notes/run, 72 onion, 75.5 s median, **46% (45/98)** draft answer-key coverage
- `agent` (3 Qs, short): 7.0 notes/run, 2.3 sources/run, 0 onion notes in 3 reruns, 100–130 s

Full technical research report (external literature + codebase audit):
`~/.gemini/antigravity-cli/brain/4a2df5a1-6697-466f-a2f8-4c09f8692da9/technical_research_report.md`

---

## Already Completed (2026-12-19)

- [x] Live FTS5 passage index (`chunks`, `bm25()` + optional reranker) in `scout.py` and `find` action in `agent_scout.py`
- [x] Adaptive two-pass web/onion budget rollover in `scout.py` (dead onion slots backfill unread web pages)
- [x] 64-bit SimHash mirror/clone collapse in `scout.py` + `page_sha256` mirror guard in `gate.py:cross_check()`
- [x] Post-redirect URL deduplication in `scout.py:load()`
- [x] `supports_params` (`categories`, `language`, `pageno`, `time_range`) in `engines.py` + `engines/searxng/engine.toml`
- [x] Sibling-bounded snippet extraction in `engines/tor66/parse.py`
- [x] Multi-engine consensus boost in `dedupe()` / `order()` / `rank()`
- [x] Pre-run `check_engines()` probe (`--no-health-check` to skip) in `scout.py` / `research.py`
- [x] `minidom.py` inline tag boundary spacing fix (stops `"pageAbout us"` fusing)
- [x] `first_json()` (`raw_decode`) replacing greedy regex in `scout.py:ask()`
- [x] Full-page `blocked()` scan (not just first `20k` chars)
- [x] `Onion-Location` HTTP header and `<meta http-equiv="onion-location">` capture & v3 validation
- [x] Thread-safety fixes (`_local` for `last_final`/`last_onion_location`, locked `net_wait_s`, cached TLS context, `model_s` timing in `agent_scout.py`, `self.round = 0` init)
- [x] Live Tor verification of 6 candidate onion engines: added **Danex** (`filtered = false`) and **Torgol** (`filtered = false`); rejected **Amnesia** (1 hit + RAT/market ads), **Submarine** (0 hits + JS nag), **GDark** (502), **Sentor** (502)
- [x] **SecureDrop Directory JSON API** engine (`engines/securedrop/`, `static = true`, zero query leak, cached once per run, `label = "verified"`)
- [x] **Wayback CDX API** fallback in `scout.py` (`WAYBACK_CAP = 5`, raw `id_` snapshot, `[Archived YYYY-MM-DD]` title, clear-web only)
- [x] Unit suite expanded to **170/170 PASS** (`tests/test_search.py`)

---

## Execution Order

### Step 1 — Measure & Audit (in progress)
- [x] Finish running S6 40-run Search+ re-benchmark (`s6-searchplus-20261219`, against untouched `6764c39` submodule): **`plain` 49% (48/98, 2 DDG-CAPTCHA zeros), `short` 61% (60/98, +15 pp!), 11.1 notes/run, 85 onion notes, 7 rejected quotes (down from 17), 0 gate refused**
- [x] Score with `eval/score.py` and compare against `49% / 46%` baseline + timing breakdown
- [x] Stop Qwen4 cleanly after benchmark completes (2 MiB VRAM used)
- [x] **`bge-m3-int8.img` attached & benchmarked inside 2-vCPU KVM guest:** `LOAD 1.05 s`, `SCORE_20 0.91 s`, `pypdfium2 5.15.2 OK`, registered in `trust/base-images.json`, default in `research.py` (`--reranker bge-m3|minilm-l6`)
- [x] Live tuned `searxng/settings.yml` deployed & verified (`general`: 30–34 results in 0.9–1.4 s, 0 unresponsive!)
- [x] `m4/relay.py` (`TOOL_PROFILES` + `reasoning_effort` `off`/`xhigh`) & `net/netproxy.py` (per-host Tor `IsolateSOCKSAuth`) pushed to `cachyos-replica` (`8811149`, 12/12 host suites / 712 checks PASS)
- [x] Inspect **SearXNG upstream engines** working vs blocked/CAPTCHA/429 on WARP (2026-12-19):
  - **Working `general` (were disabled by default!):** `brave` (20 hits, 0.81 s), `startpage` (10, 0.57 s), `wikipedia` (10, 0.64 s), `mojeek` (10, 0.64 s), `yahoo` (7, 1.68 s), `wiby` (1, 0.94 s)
  - **Working `news`:** `brave.news` (23), `duckduckgo news` (18), `bing news` (9), `wikinews` (5)
  - **Working `science`:** `europepmc` (20), `arxiv` (10), `semantic scholar` (10), `openairepublications` (6), `pubmed` (1)
  - **Working `it`:** `stackoverflow` (10), `mdn` (10), `docker hub` (10), `superuser` (7), `gentoo` (5), `askubuntu` (4), `github` (1)
  - **Blocked / broken on WARP:** `google cse` (Suspended: 429), `duckduckgo` (intermittent CAPTCHA -> caused 0 results on `q08-plain`!), `google` (access denied), `google news` (access denied), `google scholar` (access denied), `qwant` (access denied), `reuters` (HTTP error), `openairedatasets` (HTTP error), `bing` general (0 hits)
  - Updated `searxng/settings.yml` (takes effect on next SearXNG VM deploy/restart after S6 finishes)

### Step 2 — Make Qwen4 Execute Better & Faster (main bottleneck: ~60–65% of runtime)
- [ ] A/B test **`strata-qwen4-35b-a3b-custom-iq4-mtp.json`** vs **`UD-IQ3_XXS`** on tool/JSON validity, unsupported-note rate, and tok/s (AC power, guarded)
- [ ] **`cachyos-replica/m4/relay.py`**:
  - [ ] Add `reasoning_effort: "off"` and `"xhigh"` (matches installed Strata build; current relay only allows `low/medium/high/minimal`)
  - [ ] Add a **second fixed allowlisted tool profile** (`search, open, read, find, note, verify, status, finish`) strictly for scout sessions (`read/bash/edit/write` remain for builder/Pi)
  - [ ] Check Strata `0.1.77`/`0.1.78` for the inline `<tool_call>`-inside-`<think>` drop bug before turning thinking on with native tools
  - [ ] Task-specific LLM profiles: `reasoning_effort="off"`, temp `0.0–0.2` for extraction/routing/support; optional thinking on only for hard planning/gaps/synthesis
- [ ] **`cachyos-replica/m4/relay_guest.py`**:
  - [ ] Multiplex requests by ID (remove whole-request `PORT.lock`), then benchmark Strata `--slots 2` for parallel page summaries

### Step 3 — `deepscout` Harness Upgrades
- [x] **`agent_scout.py` context & feedback**:
  - [x] Switch `observe()` to **append-only** (stop mutating past messages in-place so Strata's 3 GiB `--conversation-cache-mib` hits every turn; enabled via `research.py` for agent runs)
  - [x] Run claim-support verification **inline inside `a_note()`** so Qwen sees rejections immediately and narrows claims instead of losing ~40% at the end (enabled via `research.py` for agent runs)
  - [x] Extract `L#` links from **main content DOM** first before falling back to full-page nav/footer links
  - [x] Add **sub-question checklist tracker** (`track` action, shown in `status_line()`) so the agent doesn't wander or finish early
  - [x] Add **example turns** in the system prompt
  - [ ] Investigate live why earlier agent reruns saved 0 onion notes (after S6 finishes)
- [ ] **Hybrid driver**: script scout for breadth → agent scout for link-following and gap-filling
- [x] Resumable `state.json` writer (`save_state()` in `scout.py`)
- [ ] **Harness-neutral package (`deepscout/engine/`)**: unified JSON Schema tool layer (`search, open, read, find, note, check, report_check, status`), schemas ordering `thought`/`evidence` *before* `action`/`verdict`

### Step 4 — Stronger Surface + Dark-Web Search Quality
- [ ] **`cachyos-replica/net/netproxy.py`**: **per-host Tor circuit isolation** (derive SOCKS5 auth from `(session_nonce, dst_hostname)` instead of one tuple per session)
- [x] Update Tor Browser generic User-Agent (`rv:140.0` / `Firefox/140.0` ESR) in `scout.py`
- [ ] Drop plaintext clear-web `http://` fallback over Tor (fail closed; rely on Wayback CDX instead)
- [ ] Tune **`searxng/settings.yml`** from live WARP engine audit (disable blocked/CAPTCHA/timeout engines, tune `request_timeout`, consider caching)
- [x] Canonical URL dedupe (`canon_url`: strips `www.`, scheme, fragment, `utm_*`/`fbclid`/`gclid`/`ref` tracking params)
- [x] RRF + `sources.toml` authority tier (`official`/`ngo`/`project`/`outlet`/`blog/forum`) + consensus blending in `scout.py:order()` / `rank()`, and tier/consensus tags shown to Qwen in `choose()`
- [x] `plan()` prompts concise multi-phrasing + optional `categories`/`time_range`/`language` params wired into `_take_queries()` → `search()`
- [x] Publication date extraction (`extract_page_date`: meta, `time[datetime]`, JSON-LD `datePublished`) + `extras.extract_meta()` (`trafilatura` JSON metadata: date/author/lang) + `Onion-Location` queued as a verified onion candidate in Tor mode
- [ ] Multi-phrasing query expansion + local-language queries (Persian, Russian, Chinese, Arabic, etc.) keeping original-language verbatim quotes + translation
- [x] Per-site domain-diversity cap in `scout.py:run()` pass 1 (max 1 page per hostname before backfill)
- [x] Auto `pageno: 2` fallback in `scout.py:search()` when page 1 returns `< 4` hits on `pageno`-capable engines
- [x] Official **Wikipedia MediaWiki API** engine (`engines/wikipedia/`, JSON, works in both WARP and Tor modes)
- [x] Opt-in local FTS5 research library ([library.py](file:///home/aman/deepscout/library.py)) over approved gated dossiers only
- [x] Host-side `snapshots.jsonl` quote re-verification in `gate.py` (opt-in export via `export_snapshots`; refuses spoofed `verified: true` notes)
- [x] Frozen-corpus offline regression harness (`eval/replay_bench.py`)
- [x] Headless JS browser attack surface & containment study (`docs/headless-browser-security.md`)
- [ ] Flag stale pages in `gate.md` using `published` metadata
- [ ] Hybrid driver: script scout for breadth → agent scout for link-following and gap-filling
- [x] **`pypdfium2`** PDF-to-text downloaded (`3.9M`, `pypdfium2-5.15.2`, pinned in `deps/deps.lock`), `extract_pdf()` wired in `extras.py` + `scout.py` (capped at `PAGE_CAP = 2 MiB`, `30` pages, `80k` chars)
- [x] Read-only ext4 disk image built for **`bge-reranker-v2-m3`** (`/mnt/shared/AI/vm/deepscout-deps/bge-m3-int8/bge-m3-int8.img`, `608M`, `e2fsck` clean, SHA-256 recorded in `deps/deps.lock`), `DEEPSCOUT_MODEL_DIR` mount hook wired in `extras.py` *(still needs `cachy` disk-mount flag wired after S6 finishes)*
- [ ] Log exit IP (Tor/WARP) once per run in `run.json` and `gate.md`
- [ ] Optional: cache Ahmia's hidden form token per run (test once live first)

### Step 5 — Host-Gate Trust & Rigorous Evaluation
- [ ] Export capped extracted **page snapshots** so `gate.py` independently re-verifies every quote verbatim (stop trusting guest `verified: true`) — *needs Aman's approval for export size cap*
- [x] Contradiction pairs (`find_contradictions()`) & negation-flip check inside `gate.py:report_check()` (still worth upgrading later to NLI/MiniCheck)
- [ ] Live-test full **`approve → build → no-network Pi`** flow once (unit-tested only so far)
- [ ] Build **frozen-corpus offline regression** (BrowseComp-Plus-style snapshot replay, zero Tor flakiness)
- [ ] Upgrade `eval/score.py`: fact recall, citation faithfulness, unsupported-claim rate, unique non-clone onion yield, first-try valid tool-call rate
- [ ] Finish `cachyos-replica` **M6.4** (config policy + secret scanner) and **M6.5** (content-addressed layers → `1.1.0`)

---

## Decisions / Inputs Needed from Aman

1. Write your own patterns in `blocklist.txt` (kept empty on purpose).
2. Review/finalize the DRAFT `eval/answer_keys.json`.
3. Approve:
   - [ ] Second relay tool profile + multiplexed `relay_guest.py`
   - [ ] Exporting capped page snapshots for host-side quote re-verification in `gate.py`
   - [ ] `pypdfium2` wheel download for PDF reading
   - [ ] Read-only disk image for `bge-reranker-v2-m3`
   - [ ] Dropping plaintext clear-web `http://` fallback over Tor (rely on Wayback CDX)
   - [ ] Testing `custom-iq4-mtp` vs `UD-IQ3_XXS`
