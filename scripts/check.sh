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

# 전부 `python -m` 으로 실행한다.
# 새 워크트리 venv 에 만들어지는 콘솔 런처(.exe)가 Windows 애플리케이션 제어
# 정책에 차단되는 사례가 실제로 있었다(pytest, mypy 각각 다른 작업자에게서).
# 모듈로 실행하면 파이썬 인터프리터만 띄우므로 그 경로를 타지 않는다.
# 정책을 우회하는 것이 아니라 호출 방식을 바꾸는 것이다.
step "ruff (lint)"        uv run python -m ruff check .
step "ruff (format 확인)" uv run python -m ruff format --check .
step "mypy"               uv run python -m mypy src/
step "pytest"             uv run python -m pytest -m "not slow" -q

echo
if [[ $fail -eq 0 ]]; then
  echo "ALL PASS"
else
  echo "FAILED — 위 항목을 고칠 것"
fi
exit $fail
