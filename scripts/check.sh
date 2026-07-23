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
# pytest 런처(.exe)가 새 워크트리 venv 에서 Windows 애플리케이션 제어 정책에 막히는
# 사례가 있다. 모듈로 실행하면 파이썬 인터프리터만 실행하므로 그 경로를 피한다.
step "pytest"             uv run python -m pytest -m "not slow" -q

echo
if [[ $fail -eq 0 ]]; then
  echo "ALL PASS"
else
  echo "FAILED — 위 항목을 고칠 것"
fi
exit $fail
