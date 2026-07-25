"""백테스트 실행 결과.

`BacktestEngine` 이 만들고 `research/report.py`(QuantStats 리포트)와
`research/sweep.py`(파라미터 스윕)가 소비한다. **세 곳이 공유하는 계약**이므로
바꾸려면 세 곳을 같이 본다.

## 왜 여기(engine)에 두나

이건 도메인 개념이 아니라 "한 번의 실행이 무엇을 남겼는가"라는 실행 계층의
기록이다. `core/` 에 두면 도메인이 백테스트를 알게 된다.

## 재현성

Phase 2 DoD 에 "동일 시드 2회 실행 결과가 완전 일치"가 있다. 눈으로 비교하지
않도록 `digest()` 가 거래 내역의 지문을 만든다. 두 실행의 digest 가 같으면
체결이 하나도 어긋나지 않았다는 뜻이다.
"""

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from qus.core.models import Fill, Order, Timeframe


@dataclass(frozen=True, slots=True)
class EquityPoint:
    """봉 하나가 끝난 시점의 자산 스냅샷."""

    ts: datetime
    equity: Decimal
    """현금 + 평가액."""
    cash: Decimal


@dataclass(frozen=True, slots=True)
class Rejection:
    """리스크 검사에서 거부된 신호.

    거부를 조용히 버리지 않는다 (D-006). 백테스트에서 "왜 이 신호가 주문이
    되지 않았는지"를 사후에 못 밝히면 전략을 고칠 수 없다.
    """

    ts: datetime
    symbol: str
    rule: str
    detail: str


@dataclass(frozen=True, slots=True)
class BacktestResult:
    """한 번의 백테스트가 남긴 전부."""

    strategy: str
    symbols: tuple[str, ...]
    """이 실행이 다룬 심볼들 (정렬됨). 단일심볼이면 원소 하나다 (Phase 4-1 ④-b).

    `str` 하나가 아닌 이유: 엔진이 여러 종목을 동시에 처리하면 결과도 여러 종목의
    것이다. 표시용 한 줄이 필요하면 `symbol` 프로퍼티를 쓴다.
    """

    tf: Timeframe
    start: datetime
    end: datetime

    initial_cash: Decimal
    final_equity: Decimal

    fills: Sequence[Fill]
    orders: Sequence[Order]
    equity_curve: Sequence[EquityPoint]
    rejections: Sequence[Rejection] = field(default_factory=tuple)

    realized_pnl: Decimal = Decimal(0)
    """Portfolio 가 계산한 **권위 있는** 누적 실현손익 (수수료 포함).

    리포트 계층이 체결 목록으로 손익을 다시 계산하면 평단 규칙(FIFO vs 평균단가,
    매수 수수료를 원가로 볼지 비용으로 볼지)이 갈려 같은 백테스트에 두 개의
    손익 숫자가 생긴다. 서로 다른 두 숫자는 하나의 부정확한 숫자보다 나쁘다.
    엔진이 Portfolio 의 값을 그대로 실어 보내고, 소비자는 이걸 쓴다.
    """

    @property
    def total_return_pct(self) -> Decimal:
        """총수익률(%). 비용이 이미 반영된 자산 기준이다.

        Decimal 인 이유는 이 값이 화면에 찍히는 최종 손익이기 때문이다.
        샤프·MDD 같은 통계는 리포트 계층에서 float 로 계산한다 (D-007).
        """
        if self.initial_cash == 0:
            return Decimal(0)
        return (self.final_equity - self.initial_cash) / self.initial_cash * Decimal(100)

    @property
    def symbol(self) -> str:
        """표시·파일명용 한 줄 표현. 단일심볼이면 그 심볼, 여러 개면 `+` 로 잇는다.

        리포트 제목과 파일명이 이걸 쓴다. 계산에 쓰지 말 것 — 계산은 `symbols` 로.
        """
        return "+".join(self.symbols) if self.symbols else ""

    @property
    def fill_count(self) -> int:
        return len(self.fills)

    def digest(self) -> str:
        """거래 내역의 지문 (sha256 앞 16자리).

        **재현성 검증용이다.** 같은 입력·같은 시드로 두 번 돌렸을 때 이 값이
        같아야 한다 (Phase 2 DoD). 다르면 dict 순회 순서·set 사용·부동소수
        누적 같은 비결정성이 어딘가에 있다는 뜻이다.

        자산 곡선이 아니라 **체결**만 넣는다. 체결이 같으면 자산 곡선은
        결정적으로 따라오고, 부동소수 잡음이 섞일 여지도 줄어든다.
        """
        h = hashlib.sha256()
        for f in self.fills:
            h.update(
                f"{f.ts.isoformat()}|{f.symbol}|{f.side.value}|{f.qty}|{f.price}|{f.fee}".encode()
            )
        return h.hexdigest()[:16]
