#!/usr/bin/env bash
# .env 형식 검증. 값은 절대 출력하지 않는다 — 이름 / 길이 / 판정만 찍는다.
# 사용: bash scripts/check_env.sh
set -uo pipefail

ENV_FILE="${1:-.env}"
[[ -f "$ENV_FILE" ]] || { echo "FAIL: $ENV_FILE 없음"; exit 1; }

fail=0

# .env 에서 키 값을 읽되 셸로 export 하지 않는다 (값이 로그·프로세스 목록에 남지 않게)
get() {
  sed -n -E "s/^[[:space:]]*$1=//p" "$ENV_FILE" | head -1 | sed -E 's/[[:space:]]+#.*$//' | tr -d '\r'
}

check() {
  local name="$1" rule="$2" expect="$3"
  local v; v="$(get "$name")"
  local len=${#v}
  local verdict ok=1

  if [[ -z "$v" ]]; then
    verdict="비어있음"; ok=0
  elif [[ "$v" == *"<"* || "$v" == *">"* ]]; then
    # 템플릿의 <...> 는 "여기를 채우라"는 표시다. 값의 일부가 아니므로 지워야 한다.
    verdict="꺾쇠괄호 < > 가 남아있음 (괄호를 지울 것)"; ok=0
  else
    case "$rule" in
      len)    [[ $len -eq $expect ]] || { verdict="길이 $len (기대 $expect)"; ok=0; } ;;
      minlen) [[ $len -ge $expect ]] || { verdict="길이 $len (최소 $expect)"; ok=0; } ;;
      digits) [[ "$v" =~ ^[0-9]{$expect}$ ]] || { verdict="숫자 $expect자리가 아님 (길이 $len)"; ok=0; } ;;
      prefix) [[ "$v" == "$expect"* ]] || { verdict="'$expect' 로 시작하지 않음"; ok=0; } ;;
      exact)  [[ "$v" == "$expect" ]] || { verdict="'$expect' 가 아님"; ok=0; } ;;
      any)    : ;;
    esac
  fi

  if [[ $ok -eq 1 ]]; then
    printf '  OK    %-32s (길이 %d)\n' "$name" "$len"
  else
    printf '  FAIL  %-32s %s\n' "$name" "$verdict"
    fail=1
  fi
}

echo "== 안전 게이트 =="
check KIS_ENV                        exact  paper
check LIVE_TRADING_ENABLED           exact  false

echo "== KIS 모의투자 =="
check KIS_PAPER_APP_KEY              minlen 30
check KIS_PAPER_APP_SECRET           minlen 100
check KIS_PAPER_ACCOUNT_NO           digits 8
check KIS_PAPER_ACCOUNT_PRODUCT_CODE digits 2

echo "== KIS 실전 (Phase 5 전까지 비어도 됨) =="
check KIS_LIVE_APP_KEY               minlen 30
check KIS_LIVE_APP_SECRET            minlen 100
check KIS_LIVE_ACCOUNT_NO            digits 8
check KIS_LIVE_ACCOUNT_PRODUCT_CODE  digits 2
check KIS_HTS_ID                     minlen 1

echo "== Alpaca =="
check ALPACA_API_KEY                 minlen 18
check ALPACA_API_SECRET              minlen 30
check ALPACA_DATA_FEED               exact  iex

echo
if [[ $fail -eq 0 ]]; then
  echo "형식 검증 통과. (실제 인증 성공 여부는 Phase 4에서 네트워크로 확인)"
else
  echo "위 FAIL 항목을 .env 에서 수정하세요."
fi
exit $fail
