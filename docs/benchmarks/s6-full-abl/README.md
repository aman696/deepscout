# S6 full evaluation, 2026-12-19

40 runs: 20 questions (`eval/questions.json`) x profiles plain and short. Abliterated Qwen4-35B-A3B (UD-IQ3_XXS),
script scout, engines SearXNG (web) + Ahmia and VormWeb (onion). Before parallel engines, prefetch, cleaner and reranker.

| Profile | Runs | Notes per run | Onion notes | Median time | Refused by gate | Answer-key coverage |
|---|---|---|---|---|---|---|
| plain | 20/20 | 6.6 | 0 | 45 s | 0 | 49% (48/98) |
| short | 20/20 | 9.6 | 72 | 76 s | 0 | 46% (45/98) |

Files: `summary.json` (bench output), `runs.txt` (one line per run). Coverage from `eval/score.py` with the DRAFT
answer keys. This is the baseline for the next full run.
