"""Host-only tests for deep search: HTML reader, engine plug-ins, scout loop (fake Qwen, fake fetch), gate, staging.
No VM, no network, no Qwen. The checks are in search_*_tests.py; this runs them all in one process, engines first
(they set up the result pages the others use)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import search_base           # noqa: E402
import search_agent_tests    # noqa: E402
import search_engine_tests   # noqa: E402
import search_footprint_tests    # noqa: E402
import search_gate_tests     # noqa: E402
import search_page_tests     # noqa: E402
import search_ranking_tests  # noqa: E402
import search_research_tests     # noqa: E402
import search_scout_tests    # noqa: E402
import search_staging_tests  # noqa: E402

for part in (search_engine_tests, search_scout_tests, search_page_tests, search_ranking_tests, search_agent_tests,
             search_gate_tests, search_footprint_tests, search_research_tests, search_staging_tests):
    part.run()

print('SEARCH UNIT:', 'PASS' if search_base.all_passed() else 'FAIL')
sys.exit(0 if search_base.all_passed() else 1)
