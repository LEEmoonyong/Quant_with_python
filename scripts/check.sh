#!/usr/bin/env bash
# CI 대용 전체 검사. 커밋 전에 이게 통과해야 한다.
# 사용: bash scripts/check.sh
set -uo pipefail
cd "$(dirname "$0")/.."

fail=0
step() {
  echo
  echo "=== $1 ==="
  shift
  "$@" || fail=1
}

step "ruff (lint)"        uv run ruff check .
step "ruff (format 확인)" uv run ruff format --check .
step "mypy"               uv run mypy src/
step "pytest"             uv run pytest -m "not slow" -q

echo
if [[ $fail -eq 0 ]]; then
  echo "ALL PASS"
else
  echo "FAILED — 위 항목을 고칠 것"
fi
exit $fail
