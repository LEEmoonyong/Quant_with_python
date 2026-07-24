"""순수 파이썬 AES-256-CBC 정확성 검증 (§18-2 체결통보 복호화).

**NIST SP 800-38A F.2.6 벡터**로 못박는다. 이 표준 벡터를 통과하면 구현이
표준을 정확히 따른다는 뜻이다 — 자체 구현이라 이 검증이 없으면 신뢰할 수 없다.
"""

import pytest

from qus.adapters.kis._aes import aes_cbc_decrypt

# NIST SP 800-38A F.2.6 CBC-AES256
_KEY = bytes.fromhex("603deb1015ca71be2b73aef0857d77811f352c073b6108d72d9810a30914dff4")
_IV = bytes.fromhex("000102030405060708090a0b0c0d0e0f")
_CT = bytes.fromhex(
    "f58c4c04d6e5f1ba779eabfb5f7bfbd6"
    "9cfc4e967edb808d679f777bc6702c7d"
    "39f23369a9d9bacfa530e26304231461"
    "b2eb05e2c39be9fcda6c19078c6a9d1b"
)
_PT = bytes.fromhex(
    "6bc1bee22e409f96e93d7e117393172a"
    "ae2d8a571e03ac9c9eb76fac45af8e51"
    "30c81c46a35ce411e5fbc1191a0a52ef"
    "f69f2445df4f9b17ad2b417be66c3710"
)


def test_nist_vector_no_padding() -> None:
    assert aes_cbc_decrypt(_KEY, _IV, _CT, unpad=False) == _PT


def test_pkcs7_roundtrip_single_block() -> None:
    # 위 벡터의 첫 블록만 PKCS7(패딩 16)로 감싸 복호화가 언패딩까지 맞는지.
    # 평문 "hi" + PKCS7 → 한 블록을 위 키/iv 로 암호화한 값을 하드코딩하지 않고,
    # unpad=False 경로가 이미 검증됐으므로 언패딩 함수만 별도로 확인한다.
    from qus.adapters.kis._aes import _pkcs7_unpad

    assert _pkcs7_unpad(b"hi" + bytes([14]) * 14) == b"hi"
    assert _pkcs7_unpad(bytes([16]) * 16) == b""


def test_rejects_bad_key_length() -> None:
    with pytest.raises(ValueError):
        aes_cbc_decrypt(b"short", _IV, _CT)


def test_rejects_bad_iv_length() -> None:
    with pytest.raises(ValueError):
        aes_cbc_decrypt(_KEY, b"short", _CT)


def test_rejects_non_block_ciphertext() -> None:
    with pytest.raises(ValueError):
        aes_cbc_decrypt(_KEY, _IV, b"123")


def test_rejects_bad_padding() -> None:
    from qus.adapters.kis._aes import _pkcs7_unpad

    with pytest.raises(ValueError):
        _pkcs7_unpad(b"\x00" * 16)  # 마지막 바이트 0 → 잘못된 패딩
