"""패키지가 설치·임포트 가능한지 확인하는 최소 테스트."""

import qus


def test_패키지_버전이_노출된다():
    assert qus.__version__ == "0.1.0"
