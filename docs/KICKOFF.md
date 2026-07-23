# KICKOFF.md — Claude Code **데스크톱 앱** 사용법

> CLI가 아니라 데스크톱 앱(Code 탭) 기준. 엔진은 같지만 세션 관리·권한·워크트리 동작이 다르다.
> macOS 기준 단축키. Windows는 `Cmd` → `Ctrl`.

---

## 0. 최초 1회 세팅 ★반드시 먼저★

### 0-1. 데이터 디렉터리를 리포 **바깥**으로 뺀다

데스크톱 앱은 **세션마다 Git worktree를 새로 만든다** (`<project>/.claude/worktrees/`).
`data/` 는 `.gitignore` 대상이므로 **새 세션에는 DuckDB도 Parquet도 없다.**
세션을 하나 새로 열 때마다 10년치 일봉을 다시 받게 된다.

→ `.env` 를 이렇게 바꾼다:

```bash
DATA_DIR=/Users/<you>/quant-us-data
DUCKDB_PATH=/Users/<you>/quant-us-data/qus.duckdb
STATE_DB_PATH=/Users/<you>/quant-us-data/state.sqlite
```

수집한 시세와 포지션 상태는 코드가 아니다. 리포 안에 둘 이유가 없다.

### 0-2. `.worktreeinclude` 를 만든다

`.env` 도 gitignore 대상이라 새 워크트리에 복사되지 않는다. 세션마다 API 키를 다시 넣게 된다.

프로젝트 루트에 `.worktreeinclude` 파일 생성:

```
.env
```

### 0-3. 프로젝트 폴더 열기

Code 탭 → **+ New session** (`Cmd+N`) → 프로젝트 폴더 선택 → Environment는 **Local**.

> Windows 사용자는 Git for Windows가 먼저 설치돼 있어야 Code 탭이 동작한다.

---

## 1. 권한 모드 — Phase별로 바꾼다

| 상황 | 모드 | 이유 |
|---|---|---|
| 새 Phase 설계 / 큰 리팩터링 | **Plan** | 코드를 안 건드리고 접근법만 제시. 승인 후 실행 |
| Phase 0~3 (core, 백테스트) | **Accept edits** | 파일 편집은 자동, 터미널 명령은 확인 |
| **Phase 4~5 (KIS 어댑터, 실매매)** | **Manual** | 주문 로직은 diff를 한 줄씩 본다. 절대 자동화하지 않는다 |

`Cmd+Shift+M` 으로 모드 전환.

**Bypass permissions 는 이 프로젝트에서 쓰지 않는다.** 실계좌 API 키가 있는 리포다.

기본값 고정은 `~/.claude/settings.json`:
```json
{ "permissions": { "defaultMode": "plan" } }
```

---

## 2. 시작 프롬프트

새 세션(`Cmd+N`)을 열고 **Plan 모드**에서:

```
이 프로젝트를 시작한다. @CLAUDE.md @docs/SPEC.md @docs/ARCHITECTURE.md
@docs/DECISIONS.md @docs/ROADMAP.md 를 읽어라.

DECISIONS.md 는 다른 문서보다 우선한다.

1. 이해한 아키텍처를 5줄 이내로 요약해라.
2. 문서 간 모순이나 내 결정이 필요한 지점을 질문 목록으로 정리해라. 추측 금지.
3. ROADMAP Phase 0 을 어떤 순서로 처리할지 계획을 제시해라.
```

`@` 를 치면 파일 자동완성이 뜬다. 파일명을 직접 쓰는 것보다 이쪽이 확실하다.

---

## 3. Phase 진행 — 세션을 나눈다

CLI의 `/clear` 대신 **Phase마다 새 세션**(`Cmd+N`)을 연다. 각 세션은 독립된 컨텍스트와 워크트리를 갖는다.

```
@CLAUDE.md @docs/ARCHITECTURE.md @docs/DECISIONS.md @docs/ROADMAP.md 를 읽어라.

Phase N 의 첫 번째 미완료 태스크 하나만 처리해라.
테스트를 먼저 작성하고, 통과시킨 뒤, 커밋해라.
끝나면 ROADMAP.md 체크박스를 갱신하고 멈춰라. 다음 태스크로 넘어가지 마라.
```

세션 제목은 상단 툴바에서 클릭해 `Phase 2 - SimBroker` 처럼 바꿔둔다. 사이드바에서 찾기 쉬워진다.

**병렬 세션 주의**: 워크트리가 분리되므로 서로 다른 Phase를 동시에 돌리면 나중에 머지 충돌이 난다.
이 프로젝트는 계층 의존이 강해서(core → engine → adapters) **순차 진행을 권한다.**
병렬로 쓸 만한 조합은 "Phase 구현 세션" + "문서 정리 세션" 정도.

컨텍스트가 차면 자동 요약되지만, `/compact` 로 미리 정리할 수 있다. 우측 상단 usage ring에서 현재 컨텍스트 사용량을 확인.

---

## 4. 데스크톱에서 특히 유용한 것

### 4-1. Diff 뷰에 코드 리뷰를 남긴다 (`Cmd+Shift+D`)

이 프로젝트에서 가장 값어치 있는 기능이다. diff의 특정 줄을 클릭하면 코멘트 박스가 뜬다.
여러 줄에 남기고 `Cmd+Enter` 로 한꺼번에 제출하면 Claude가 읽고 고친다.

주문 로직·리스크 검사 코드는 반드시 이렇게 본다:
- `src/qus/core/risk.py` 의 각 규칙이 AND 조건으로 걸리는가
- `kis_broker.py` 에 `except: pass` 가 없는가
- `Decimal` 이 어디서 `float` 로 새는가

diff 뷰 우상단의 **Review code** 를 누르면 Claude가 자체 리뷰 코멘트를 단다. 컴파일 에러·명백한 로직 버그·보안 이슈 위주로 잡아준다.

### 4-2. 사이드 챗 (`Cmd+;`)

메인 세션 흐름을 깨지 않고 질문할 수 있다. 세션 컨텍스트는 읽지만 대화에 남지 않는다.

- "이 슬리피지 계산이 왜 이렇게 되어 있지?"
- "지금 구현이 DECISIONS.md D-008 과 일치하나?"

메인 세션의 컨텍스트를 잡아먹지 않는 게 핵심이다.

### 4-3. 통합 터미널 (`Ctrl+~`)

세션과 같은 작업 디렉터리에서 열린다. 직접 확인할 것들:

```bash
uv run pytest -m "not slow"
uv run mypy src/
git log --oneline -10
grep -rn "float(" src/qus/core/     # D-007 위반 색출
grep -rn "^import \|^from " src/qus/core/ | grep -v "qus\.\|numpy\|typing\|datetime\|decimal\|abc\|enum\|dataclasses"
```

마지막 줄은 `core/` 순수성(D-001) 자가 점검용이다. 결과가 비어야 정상.

### 4-4. 브라우저 페인 (`Cmd+Shift+B`)

KIS API 포털 문서를 옆에 띄워두고 작업할 수 있다. 어댑터 필드명 확인할 때 앱을 안 옮겨도 된다.
Phase 2에서 QuantStats HTML 리포트도 여기서 바로 열린다 — 채팅의 파일 경로를 클릭하면 뜬다.

### 4-5. 파일 첨부

KIS 포털 스크린샷을 프롬프트에 드래그하면 된다. `docs/KIS_NOTES.md` 에 없는 필드 스펙을 확인시킬 때 유용하다. **추측하게 두는 것보다 스크린샷을 주는 게 낫다.**

### 4-6. Scheduled tasks (Phase 1 이후)

일봉 증분 수집을 매일 자동 실행시킬 수 있다. Phase 1이 끝나면 설정한다.
단, **실매매 실행에는 쓰지 않는다.** 데이터 수집 전용.

---

## 5. 자주 쓸 프롬프트

**규칙 위반 점검**
```
@CLAUDE.md @docs/DECISIONS.md 의 규칙을 하나씩 대조해서 방금 작성한 코드를 점검해라.
특히 D-001(core 순수성), D-007(Decimal/float 경계), D-008(D1 봉 소스)을 확인해라.
위반이 있으면 수정해라.
```

**대칭성 검증 (Phase 3 핵심)**
```
BacktestEngine 결과와 LiveEngine + ReplayFeed 결과의 거래 내역이 완전히 일치하는지
검증하는 테스트를 작성해라. 불일치하면 원인을 찾아 고쳐라.
테스트를 느슨하게 만들어서 통과시키지 마라.
```

**KIS 어댑터 작업 시** (Manual 모드로 전환 후)
```
@docs/KIS_NOTES.md 를 읽어라. 여기 없는 KIS API 스펙은 추측하지 말고 나에게 질문해라.
요청 필드명, TR ID, 응답 구조는 절대 추측 금지다.
```

**Plan 모드에서 큰 변경 전**
```
Plan 모드다. 무엇을 왜 바꾸는지, 영향받는 파일 목록, 되돌리는 방법을 제시해라.
```

---

## 6. 위험 신호 — 이런 게 보이면 멈춘다

- "테스트를 간단히 수정해서 통과시켰습니다" → 버그를 숨긴 것
- `src/qus/core/` 에 `import pandas`, `import talib` 등장 → D-001 위반, 설계 붕괴 시작
- 백테스트 샤프지수 3 초과 → look-ahead 버그일 확률이 압도적
- KIS 필드명이 문서에 없는데 코드에 등장 → 추측한 것
- 주문 로직에 `try/except: pass` → 돈이 새는 자리
- diff에 `.env` 나 API 키가 보임 → 즉시 중단, 커밋 이력 확인

---

## 7. Phase 5(실전) 진입 전 최종 체크

- [ ] 권한 모드가 **Manual** 인가
- [ ] `LIVE_TRADING_ENABLED` 를 켜는 지점이 코드에서 단 한 곳인가
- [ ] 킬스위치를 **실행 중에** 실제로 눌러봤는가
- [ ] 프로세스를 강제 종료했다 재시작해서 포지션이 복구되는가
- [ ] 네트워크를 끊었다 붙였을 때 웹소켓 구독이 복구되는가
- [ ] 주문 타임아웃을 인위적으로 만들었을 때 중복 주문이 안 나가는가
- [ ] `git log -p` 로 `.env` 가 커밋된 적이 없는지 확인했는가
- [ ] 최대 손실 시나리오 금액이 감당 가능한가

> 실매매는 **워크트리 세션이 아니라 메인 체크아웃에서** 실행한다.
> 워크트리는 실험용 브랜치다. 실계좌를 실험 브랜치로 돌리지 않는다.
