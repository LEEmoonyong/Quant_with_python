"""순수 파이썬 AES-256-CBC 복호화 (KIS 체결통보 복호화용, §18-2).

**왜 순수 파이썬인가**: 이 개발 환경은 서명 없는 네이티브 확장 DLL 을 애플리케이션
제어 정책으로 막는다(pandas 3.x·pyarrow·mypy 실측, PHASE4_HANDOFF §4). `cryptography`·
`pycryptodome` 은 전부 네이티브라 같은 벽에 부딪힌다. 체결통보 프레임은 작고 드물어
속도가 문제되지 않으므로, 의존성 없는 순수 파이썬 구현이 가장 안전하다.

**범위는 복호화만.** KIS 는 구독 성공 응답의 `output.{key,iv}` 로 AES-256-CBC(PKCS7)
암호문을 준다(§18-2). 우리는 받은 것을 푸는 쪽만 필요하다. NIST SP 800-38A F.2.6
벡터로 정확성을 검증한다(테스트).
"""

_SBOX = bytes.fromhex(
    "637c777bf26b6fc53001672bfed7ab76"
    "ca82c97dfa5947f0add4a2af9ca472c0"
    "b7fd9326363ff7cc34a5e5f171d83115"
    "04c723c31896059a071280e2eb27b275"
    "09832c1a1b6e5aa0523bd6b329e32f84"
    "53d100ed20fcb15b6acbbe394a4c58cf"
    "d0efaafb434d338545f9027f503c9fa8"
    "51a3408f929d38f5bcb6da2110fff3d2"
    "cd0c13ec5f974417c4a77e3d645d1973"
    "60814fdc222a908846eeb814de5e0bdb"
    "e0323a0a4906245cc2d3ac629195e479"
    "e7c8376d8dd54ea96c56f4ea657aae08"
    "ba78252e1ca6b4c6e8dd741f4bbd8b8a"
    "703eb5664803f60e613557b986c11d9e"
    "e1f8981169d98e949b1e87e9ce5528df"
    "8ca1890dbfe6426841992d0fb054bb16"
)
_INV_SBOX = bytes(256)


def _build_inv_sbox() -> bytes:
    inv = bytearray(256)
    for i, s in enumerate(_SBOX):
        inv[s] = i
    return bytes(inv)


_INV_SBOX = _build_inv_sbox()

_RCON = (0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36, 0x6C, 0xD8, 0xAB, 0x4D)


def _xtime(a: int) -> int:
    a <<= 1
    if a & 0x100:
        a ^= 0x11B
    return a & 0xFF


def _mul(a: int, b: int) -> int:
    """GF(2^8) 곱셈."""
    p = 0
    for _ in range(8):
        if b & 1:
            p ^= a
        b >>= 1
        a = _xtime(a)
    return p


def _key_expansion(key: bytes) -> list[list[int]]:
    """AES-256(Nk=8, Nr=14) 키 스케줄. 라운드키 15개(각 16바이트)를 반환."""
    nk, nr = 8, 14
    words: list[list[int]] = [list(key[4 * i : 4 * i + 4]) for i in range(nk)]
    for i in range(nk, 4 * (nr + 1)):
        temp = list(words[i - 1])
        if i % nk == 0:
            temp = temp[1:] + temp[:1]  # RotWord
            temp = [_SBOX[b] for b in temp]  # SubWord
            temp[0] ^= _RCON[i // nk - 1]
        elif i % nk == 4:
            temp = [_SBOX[b] for b in temp]
        words.append([words[i - nk][j] ^ temp[j] for j in range(4)])
    round_keys = []
    for r in range(nr + 1):
        rk: list[int] = []
        for w in range(4):
            rk.extend(words[4 * r + w])
        round_keys.append(rk)
    return round_keys


def _add_round_key(state: list[int], rk: list[int]) -> None:
    for i in range(16):
        state[i] ^= rk[i]


def _inv_sub_bytes(state: list[int]) -> None:
    for i in range(16):
        state[i] = _INV_SBOX[state[i]]


def _inv_shift_rows(state: list[int]) -> None:
    # 상태는 열 우선(column-major): state[r + 4c].
    new = list(state)
    for r in range(1, 4):
        for c in range(4):
            new[r + 4 * c] = state[r + 4 * ((c - r) % 4)]
    state[:] = new


def _inv_mix_columns(state: list[int]) -> None:
    for c in range(4):
        i = 4 * c
        a0, a1, a2, a3 = state[i], state[i + 1], state[i + 2], state[i + 3]
        state[i] = _mul(a0, 14) ^ _mul(a1, 11) ^ _mul(a2, 13) ^ _mul(a3, 9)
        state[i + 1] = _mul(a0, 9) ^ _mul(a1, 14) ^ _mul(a2, 11) ^ _mul(a3, 13)
        state[i + 2] = _mul(a0, 13) ^ _mul(a1, 9) ^ _mul(a2, 14) ^ _mul(a3, 11)
        state[i + 3] = _mul(a0, 11) ^ _mul(a1, 13) ^ _mul(a2, 9) ^ _mul(a3, 14)


def _decrypt_block(block: bytes, round_keys: list[list[int]]) -> bytes:
    nr = len(round_keys) - 1
    state = list(block)
    _add_round_key(state, round_keys[nr])
    for r in range(nr - 1, 0, -1):
        _inv_shift_rows(state)
        _inv_sub_bytes(state)
        _add_round_key(state, round_keys[r])
        _inv_mix_columns(state)
    _inv_shift_rows(state)
    _inv_sub_bytes(state)
    _add_round_key(state, round_keys[0])
    return bytes(state)


def _pkcs7_unpad(data: bytes) -> bytes:
    if not data:
        raise ValueError("빈 평문")
    pad = data[-1]
    if pad < 1 or pad > 16 or pad > len(data):
        raise ValueError(f"잘못된 PKCS7 패딩: {pad}")
    if data[-pad:] != bytes([pad]) * pad:
        raise ValueError("PKCS7 패딩 바이트 불일치")
    return data[:-pad]


def aes_cbc_decrypt(key: bytes, iv: bytes, ciphertext: bytes, *, unpad: bool = True) -> bytes:
    """AES-256-CBC 복호화. KIS 체결통보용 (§18-2).

    `key` 32바이트, `iv` 16바이트, `ciphertext` 는 16바이트 배수. 기본은 PKCS7 언패딩.
    """
    if len(key) != 32:
        raise ValueError(f"AES-256 키는 32바이트여야 한다: {len(key)}")
    if len(iv) != 16:
        raise ValueError(f"IV 는 16바이트여야 한다: {len(iv)}")
    if len(ciphertext) == 0 or len(ciphertext) % 16 != 0:
        raise ValueError(f"암호문 길이가 16의 배수가 아니다: {len(ciphertext)}")

    round_keys = _key_expansion(key)
    out = bytearray()
    prev = iv
    for i in range(0, len(ciphertext), 16):
        block = ciphertext[i : i + 16]
        plain = _decrypt_block(block, round_keys)
        out.extend(p ^ q for p, q in zip(plain, prev, strict=True))
        prev = block
    return _pkcs7_unpad(bytes(out)) if unpad else bytes(out)
