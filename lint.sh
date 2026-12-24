#!/usr/bin/env bash
# Lint: ruff (pyflakes + syntax errors only, no style rules; also syntax that Python 3.11 cannot read) and shellcheck (warnings and up). Needs both on PATH.
set -uo pipefail
cd "$(dirname "$0")" || exit 1
fail=0
for t in ruff shellcheck; do command -v "$t" >/dev/null || { echo "lint: $t not found"; exit 2; }; done
ruff check --select F,E9 --target-version py311 . || fail=1
mapfile -t sh < <(git ls-files '*.sh')
shellcheck -S warning "${sh[@]}" || fail=1
[ "$fail" = 0 ] && echo "LINT: PASS (ruff + shellcheck on ${#sh[@]} shell file(s))" || echo "LINT: FAIL"
exit "$fail"
