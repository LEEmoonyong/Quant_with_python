"""심볼 → 미국 거래소 매핑 로더 (Phase 4-1 ④, KIS_NOTES §11 의 열린 질문을 닫는다).

**core 바깥이다.** 매핑 자체는 `config/exchanges.yaml` 에 정적으로 커밋되어 있고,
이 모듈은 그걸 읽어 검증한 뒤 `resolve_exchange` 콜백을 만든다.

## 왜 기본값을 두지 않는가

KIS 해외주식 주문은 `OVRS_EXCG_CD`(NASD/NYSE/AMEX)가 필수다 (KIS_NOTES §12).
이전 구현은 `KISBroker`·`KisFeed` 가 **모든 심볼을 NASDAQ 으로 가정**했다. 페이퍼
단계에서는 나스닥 종목만 다뤄 문제가 드러나지 않지만, NYSE 종목을 거래하는 순간
거래소가 틀린 주문이 나간다. 거부되면 다행이고 엉뚱하게 체결되면 더 나쁘다.

그래서 이 모듈이 만드는 resolver 는 **매핑에 없는 심볼에 대해 `ConfigError` 를
던진다.** 기본값으로 때우지 않는다 — 조용히 틀린 주문보다 시끄럽게 멈추는 쪽이
싸다는 것이 이 프로젝트의 일관된 선택이다 (D-006, D-011, D-014).

## 거래소 코드 체계가 3개라는 점

`UsExchange` 는 도메인 표현이고, 실제 전문 코드는 용도마다 다르다 (KIS_NOTES §15·§20):
주문 `NASD/NYSE/AMEX`, 현재가·시세 `NAS/NYS/AMS`, 웹소켓 `DNAS...`.
그 변환은 전부 `src/qus/adapters/kis/codec.py` 가 단일 관리한다. 이 모듈은
**어느 거래소인가**만 답하고 전문 코드는 만들지 않는다.
"""

from collections.abc import Callable, Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Any

import structlog
import yaml

from qus.adapters.kis.codec import UsExchange
from qus.core.errors import ConfigError

logger = structlog.get_logger(__name__)

#: 리포지토리 루트 기준 상대 경로. 절대 경로는 호출부가 만든다.
DEFAULT_EXCHANGES_PATH = Path("config/exchanges.yaml")

#: YAML 최상위 키 → 도메인 거래소. 파일이 사람이 읽는 이름을 쓰게 하려는 매핑이다.
_SECTION_TO_EXCHANGE: dict[str, UsExchange] = {
    "NASDAQ": UsExchange.NASDAQ,
    "NYSE": UsExchange.NYSE,
    "AMEX": UsExchange.AMEX,
}


def _validate_section(section: str, raw: Any, where: Path) -> list[str]:  # noqa: ANN401
    # Any 를 쓰는 이유: YAML 이 무엇을 돌려줄지 알 수 없다. 검증이 이 함수의 목적이다.
    if raw is None:
        # `AMEX: []` 를 `AMEX:` 로 쓴 경우. 빈 섹션은 정상이다(아직 거래 안 함).
        return []
    if not isinstance(raw, list):
        raise ConfigError(f"{where}: section {section!r} must be a list, got {type(raw).__name__}")

    symbols: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise ConfigError(
                f"{where}: section {section!r} has a non-string symbol: {item!r} "
                f"({type(item).__name__})"
            )
        symbol = item.strip().upper()
        if not symbol:
            raise ConfigError(f"{where}: section {section!r} has an empty symbol")
        symbols.append(symbol)
    return symbols


def load_exchange_map(
    path: str | Path = DEFAULT_EXCHANGES_PATH,
) -> Mapping[str, UsExchange]:
    """`config/exchanges.yaml` 을 읽어 `심볼 → UsExchange` 로 만든다.

    한 심볼이 두 거래소에 있으면 `ConfigError` 다. 그건 사람이 잘못 적은 것이고,
    둘 중 하나를 조용히 고르면 주문이 틀린 거래소로 나간다.
    """
    p = Path(path)
    if not p.exists():
        raise ConfigError(f"exchange map file not found: {p}")

    with p.open(encoding="utf-8") as f:
        data = yaml.safe_load(f)

    if not isinstance(data, dict):
        raise ConfigError(f"{p}: exchange map must be a mapping, got {type(data).__name__}")

    mapping: dict[str, UsExchange] = {}
    for section, raw in data.items():
        if section not in _SECTION_TO_EXCHANGE:
            raise ConfigError(
                f"{p}: unknown exchange section {section!r} "
                f"(supported: {', '.join(sorted(_SECTION_TO_EXCHANGE))})"
            )
        exchange = _SECTION_TO_EXCHANGE[section]
        for symbol in _validate_section(section, raw, p):
            if symbol in mapping and mapping[symbol] is not exchange:
                raise ConfigError(
                    f"{p}: symbol {symbol!r} appears in two exchanges "
                    f"({mapping[symbol].value} and {exchange.value})"
                )
            mapping[symbol] = exchange

    logger.info("exchange map loaded", path=str(p), symbols=len(mapping))
    return MappingProxyType(mapping)


def make_exchange_resolver(
    mapping: Mapping[str, UsExchange],
) -> Callable[[str], UsExchange]:
    """`KISBroker`/`KisFeed` 에 주입할 `resolve_exchange` 콜백을 만든다.

    **모르는 심볼은 `ConfigError` 다.** 기본값(NASDAQ)으로 넘기지 않는다 — 그게
    이 모듈이 존재하는 이유다(모듈 docstring 참고). 주문 직전이 아니라 여기서
    막히므로, 잘못된 주문이 네트워크로 나가기 전에 멈춘다.
    """

    def resolve(symbol: str) -> UsExchange:
        key = symbol.strip().upper()
        exchange = mapping.get(key)
        if exchange is None:
            raise ConfigError(
                f"거래소를 모르는 심볼이다: {symbol!r}. "
                f"config/exchanges.yaml 에 추가할 것 "
                f"(현재 {len(mapping)}개 등록됨). "
                "기본값으로 주문을 내지 않는다 — 거래소가 틀리면 주문이 잘못 나간다"
            )
        return exchange

    return resolve


def load_exchange_resolver(
    path: str | Path = DEFAULT_EXCHANGES_PATH,
) -> Callable[[str], UsExchange]:
    """로드 + resolver 생성을 한 번에. 배선부(`cli.py`)가 쓰는 진입점이다."""
    return make_exchange_resolver(load_exchange_map(path))


#: 섹션 헤더를 찾기 위한 접두. 파일 형식은 `NASDAQ:` / `NYSE:` / `AMEX:` 세 개뿐이다.
_EXCHANGE_TO_SECTION: dict[UsExchange, str] = {v: k for k, v in _SECTION_TO_EXCHANGE.items()}


def add_symbol(
    symbol: str,
    exchange: UsExchange,
    path: str | Path = DEFAULT_EXCHANGES_PATH,
) -> bool:
    """심볼을 매핑 파일에 추가한다. 이미 있으면 `False`(변경 없음).

    **주석을 살려 둔 채 텍스트로 덧붙인다.** `yaml.safe_dump` 로 다시 쓰면 파일
    상단의 설명(왜 기본값이 없는지, ARCA 를 왜 안 넣는지)이 전부 날아간다. 그
    설명이 이 파일의 절반이다.

    이미 다른 거래소에 등록된 심볼이면 `ConfigError` 다 — 조용히 옮기면 주문이
    틀린 거래소로 나간다.
    """
    ticker = symbol.strip().upper()
    if not ticker:
        raise ConfigError("빈 심볼은 추가할 수 없다")

    p = Path(path)
    existing = load_exchange_map(p)
    current = existing.get(ticker)
    if current is exchange:
        return False
    if current is not None:
        raise ConfigError(
            f"{ticker} 는 이미 {current.value} 로 등록돼 있다 "
            f"({exchange.value} 로 바꾸려면 파일을 직접 고칠 것)"
        )

    section = _EXCHANGE_TO_SECTION[exchange]
    lines = p.read_text(encoding="utf-8").split("\n")

    # `SECTION:` 헤더를 찾고, 그 아래 목록의 끝(다음 비주석 헤더 직전)에 끼워 넣는다.
    header = next(
        (i for i, line in enumerate(lines) if line.strip() == f"{section}:"),
        None,
    )
    if header is None:
        # `AMEX: []` 처럼 인라인 빈 목록인 경우 — 헤더로 펴 준다.
        inline = next(
            (
                i
                for i, line in enumerate(lines)
                if line.strip() in (f"{section}: []", f"{section}:")
            ),
            None,
        )
        if inline is None:
            raise ConfigError(f"{p}: {section} 섹션을 찾을 수 없다")
        lines[inline] = f"{section}:"
        header = inline

    end = header + 1
    while end < len(lines) and (
        lines[end].lstrip().startswith(("-", "#")) or not lines[end].strip()
    ):
        # 목록 항목·주석·빈 줄을 지나간다. 다음 섹션 헤더에서 멈춘다.
        if lines[end].strip() and not lines[end].startswith((" ", "\t", "-")):
            break
        end += 1

    # 마지막 항목 뒤의 빈 줄들은 넘기지 않고 그 앞에 넣는다.
    insert_at = end
    while insert_at > header + 1 and not lines[insert_at - 1].strip():
        insert_at -= 1

    lines.insert(insert_at, f'  - "{ticker}"')
    p.write_text("\n".join(lines), encoding="utf-8")

    # 쓴 결과가 실제로 읽히는지 즉시 확인한다. 형식을 깨뜨렸다면 여기서 드러난다.
    verify = load_exchange_map(p)
    if verify.get(ticker) is not exchange:
        raise ConfigError(f"{p}: {ticker} 추가 후 재검증 실패 — 파일 형식을 확인할 것")

    logger.info("exchange mapping added", symbol=ticker, exchange=exchange.value, path=str(p))
    return True
