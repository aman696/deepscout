# Headless JS Browser Attack Surface & Containment Analysis

Date: 2026-12-19  
Context: Evaluating whether (and how) to add JS rendering to `deepscout` inside `cachyos-replica` KVM guests without weakening anonymity, isolation, or prompt-injection defenses.

## Bottom Line Recommendation

**Do NOT add headless Chromium or Playwright to the default `scout` VM.**  
The risk-to-gain ratio is inverted for general research: **~90% of journalism/privacy/documentation/onion pages work without JS** (plus Wayback CDX + Wikipedia/SecureDrop APIs). Only add JS rendering as a **separate, opt-in, disposable `js-fetch` micro-VM** strictly for specific JS-gated pages — preferably **Lightpanda** (no compositor/GPU/fonts/images, ephemeral state) once audited, or a heavily locked-down **non-root Firefox ESR** with WebRTC/UDP/DNS completely cut off by the host filter.

## 1. Attack Surface When an AI Agent Drives a Headless Browser

| Threat Class | Concrete Failure Mode | Impact |
|---|---|---|
| **Browser engine RCE / sandbox escape** | Outdated Chromium/V8/SpiderMonkey memory-corruption or IPC bugs (e.g., Mojo sandbox escape like CVE-2025-2783; `@playwright/mcp` DNS rebinding CVE-2025-9611). | Attacker code runs inside guest. In Docker this risks host kernel escape; in `cachyos-replica` KVM it stays inside the disposable VM, **but** compromises the guest's session/transcript/model relay! |
| **WebRTC / UDP / DNS IP leaks** | Chromium/WebRTC sends STUN UDP packets that bypass SOCKS/HTTP proxies; misconfigured browsers resolve DNS locally instead of `socks5h://`. | **De-anonymizes the real IP immediately** outside Tor/WARP. |
| **Tor fingerprinting outlier** | Headless mode alters screen/WebGL/Canvas/font/AudioContext metrics and sets `navigator.webdriver = true`. Tor Browser's defense relies on *looking identical to millions of GUI users*. | Target sites detect headless bot immediately, serve CAPTCHAs/honeypots, or link sessions across visits. |
| **SSRF / internal probing** | Prompt injection hidden in a JS-rendered DOM or aria-label steers the browser to `127.0.0.1:8095` (model relay!), `169.254.169.254`, or `searxng.cachy`. | Probes local services, exhausts Qwen, or reads metadata. |
| **Indirect prompt injection (OWASP LLM01)** | JS dynamically injects invisible text (`display:none`, `opacity:0`, zero-size font, HTML comments, aria-labels) after initial HTML fetch. | Hijacks the agent's next tool call or corrupts dossier notes. |
| **State persistence / cross-site tracking** | Cookies, localStorage, IndexedDB, service workers, cache, HSTS supercookies persist across visited sites in one run. | Links unrelated research queries across sites. |
| **Resource exhaustion / DoS** | Infinite JS loops, WASM cryptominers, zip bombs, massive DOM allocations, WebSocket floods. | Stalls the scout VM and wastes laptop RAM/battery. |

## 2. Engine Comparison for `cachyos-replica`

| Engine | Memory Safety & Code Size | JS Compatibility | Tor / Anonymity Fit | Key Trade-off |
|---|---|---|---|---|
| **Headless Chromium / Playwright** | Huge C++ codebase (layout, GPU, media, PDF, WebRTC, Mojo). Requires patched builds continuously; never use `--no-sandbox`. | Best (~100% SPA compatibility) | **Poor** (telemetry hooks, different fingerprint from Tor Browser, WebRTC leak risk unless blocked at OS/network layer) | Largest attack surface & RAM (~500 MB–1+ GB/tab). |
| **Firefox ESR (locked down)** | Large C++ codebase + SpiderMonkey, though closer to Tor Browser's engine. | Very good | **Better** than Chromium, **still** diverges from GUI Tor Browser in headless mode | Smaller privacy gap than Chromium; still heavy RAM/attack surface. |
| **Lightpanda** (Zig + `html5ever` Rust + V8) | **Much smaller surface:** drops GPU compositor, CSS layout, image decoders, font rasterizers; stateless/ephemeral by design. | Good for DOM/SPA extraction (no visual rendering) | **Unknown / unproven** (V8 JS fingerprint is unique; zero Tor Browser patches) | Still embeds **V8** (JIT/C++ attack surface), so **must** sit inside a disposable KVM VM with strict caps. |
| **Servo** (Rust + SpiderMonkey) | Strong Rust memory safety for layout/DOM/net; still embeds C++ SpiderMonkey. | Partial/growing | Unproven for Tor anonymity | Better memory safety than Chromium; immature headless agent tooling. |

## 3. Mandatory Containment Controls (If Ever Added Later)

Keep **`cachyos-replica`'s existing hardware boundary** and add **browser-specific isolation**:

1. **Separate `js-fetch` VM with ZERO access to Qwen or `searxng.cachy`:**
   - The browser VM must **never** see `127.0.0.1:8095` (model relay) or `searxng.cachy` (`model = false`, `services = []`).
   - Run **non-root** inside the VM with strict `seccomp`, read-only base image, tmpfs workspace, `cpus = 1`, `memory = 1024M`, hard wall timeout (`15–30 s` per page), and **destroy the VM after each site or run**.
2. **Host-enforced network isolation (already built in `netproxy.py`!):**
   - No NIC, **TCP ports 80/443 only** -> UDP/WebRTC/STUN is **physically impossible** to leak off-host!
   - All DNS goes through Tor (`socks5h` / ATYP 3) or DoH-over-WARP.
   - Public IPs only (LAN, loopback, metadata `169.254.169.254` refused -> SSRF to host/relay/metadata blocked).
   - **Per-host Tor circuit isolation** (`IsolateSOCKSAuth` per destination domain).
3. **Disable dangerous browser capabilities:**
   - Disable **WebRTC**, **WebGL**, **Canvas readback**, **WebSockets** (unless needed), **service workers**, **geolocation**, **notifications**, **downloads**, **plugins**, **file://**, and **PDF viewer**.
   - **Ephemeral context per URL** (fresh cookie/localStorage/IndexedDB jar per fetch, zero cross-site persistence).
   - **Static read-only output:** export **only extracted visible text** (strip hidden DOM nodes, `display:none`, `aria-hidden`, `<script>`, `<style>`, comments) — never let the agent pass arbitrary JS (`page.evaluate`) or click/submit forms on untrusted sites!
4. **Keep the CaMeL split:**
   - The browser only *renders one allowed URL (`R#`/`L#`)* → outputs plain sanitized text → host gate checks it → scout LLM reads plain text. Zero credentials, zero form submission, zero persistent browser profile.
5. **Opt-in only, clear-web bias:**
   - Keep `no-JS` as the default (fast, safe, uniform). Never run JS on random `.onion` sites automatically — only when a user explicitly asks for JS rendering on a specific blocked clear-web page (e.g., Wayback CDX failed first).
