"""纯 Python 标准库实现的国密算法（SM2 加密、SM3 摘要 / HMAC-SM3、SM4-CBC-PKCS7）。

仅用于与校园财务缴费网关（pay.njfu.edu.cn）的 v2 加密协议互通，不引入任何第三方依赖。
"""

from __future__ import annotations

import os
import struct


# ---------------------------------------------------------------------------
# SM3 (GM/T 0004-2012)
# ---------------------------------------------------------------------------

_SM3_IV = (
    0x7380166F,
    0x4914B2B9,
    0x172442D7,
    0xDA8A0600,
    0xA96F30BC,
    0x163138AA,
    0xE38DEE4D,
    0xB0FB0E4E,
)


def _rotl32(x: int, n: int) -> int:
    n &= 31
    return ((x << n) | (x >> (32 - n))) & 0xFFFFFFFF


def _sm3_p0(x: int) -> int:
    return x ^ _rotl32(x, 9) ^ _rotl32(x, 17)


def _sm3_p1(x: int) -> int:
    return x ^ _rotl32(x, 15) ^ _rotl32(x, 23)


def _sm3_compress(v: list[int], block: bytes) -> list[int]:
    w = list(struct.unpack(">16I", block))
    for j in range(16, 68):
        w.append(
            _sm3_p1(w[j - 16] ^ w[j - 9] ^ _rotl32(w[j - 3], 15))
            ^ _rotl32(w[j - 13], 7)
            ^ w[j - 6]
        )
    w1 = [w[j] ^ w[j + 4] for j in range(64)]

    a, b, c, d, e, f, g, h = v
    for j in range(64):
        tj = 0x79CC4519 if j < 16 else 0x7A879D8A
        ss1 = _rotl32((_rotl32(a, 12) + e + _rotl32(tj, j)) & 0xFFFFFFFF, 7)
        ss2 = ss1 ^ _rotl32(a, 12)
        if j < 16:
            ff = a ^ b ^ c
            gg = e ^ f ^ g
        else:
            ff = (a & b) | (a & c) | (b & c)
            gg = (e & f) | ((~e & 0xFFFFFFFF) & g)
        tt1 = (ff + d + ss2 + w1[j]) & 0xFFFFFFFF
        tt2 = (gg + h + ss1 + w[j]) & 0xFFFFFFFF
        d = c
        c = _rotl32(b, 9)
        b = a
        a = tt1
        h = g
        g = _rotl32(f, 19)
        f = e
        e = _sm3_p0(tt2)

    return [
        a ^ v[0],
        b ^ v[1],
        c ^ v[2],
        d ^ v[3],
        e ^ v[4],
        f ^ v[5],
        g ^ v[6],
        h ^ v[7],
    ]


def sm3_hash(data: bytes) -> bytes:
    """计算 SM3 摘要（32 字节）。"""
    bit_len = len(data) * 8
    padded = bytearray(data)
    padded.append(0x80)
    while (len(padded) % 64) != 56:
        padded.append(0)
    padded.extend(struct.pack(">Q", bit_len))

    v = list(_SM3_IV)
    for i in range(0, len(padded), 64):
        v = _sm3_compress(v, bytes(padded[i : i + 64]))
    return struct.pack(">8I", *v)


def hmac_sm3(key: bytes, msg: bytes) -> bytes:
    """基于 SM3 的标准 HMAC（RFC 2104，块长 64 字节）。"""
    block_size = 64
    if len(key) > block_size:
        key = sm3_hash(key)
    key = key.ljust(block_size, b"\x00")
    o_pad = bytes(b ^ 0x5C for b in key)
    i_pad = bytes(b ^ 0x36 for b in key)
    return sm3_hash(o_pad + sm3_hash(i_pad + msg))


# ---------------------------------------------------------------------------
# SM4 (GM/T 0002-2012) - CBC + PKCS#7
# ---------------------------------------------------------------------------

_SM4_SBOX = bytes.fromhex(
    "d690e9fecc e13db716b6 14c228fb2c 052b679a76 2abe04c3aa 4413264986 06999c4250 f491ef987a"
    "33540b43ed cfac62e4b3 1ca9c908e8 9580df94fa 758f3fa647 07a7fcf373 17ba83593c 19e6854fa8"
    "686b81b271 64da8bf8eb 0f4b70569d 351e240e5e 6358d1a225 227c3b0121 7887d40046 579fd32752"
    "4c3602e7a0 c4c89eeabf 8ad240c738 b5a3f7f2ce f96115a1e0 ae5da49b34 1a55ad9332 30f58cb1e3"
    "1df6e22e82 66ca60c029 23ab0d534e 6fd5db3745 defd8e2f03 ff6a726d6c 5b518d1baf 92bbddbc7f"
    "11d95c411f 105ad80ac1 3188a5cd7b bd2d74d012 b8e5b4b089 69974a0c96 777e65b9f1 09c56ec684"
    "18f07dec3a dc4d2079ee 5f3ed7cb39 48"
)

_SM4_FK = (0xA3B1BAC6, 0x56AA3350, 0x677D9197, 0xB27022DC)
_SM4_CK = (
    0x00070E15, 0x1C232A31, 0x383F464D, 0x545B6269,
    0x70777E85, 0x8C939AA1, 0xA8AFB6BD, 0xC4CBD2D9,
    0xE0E7EEF5, 0xFC030A11, 0x181F262D, 0x343B4249,
    0x50575E65, 0x6C737A81, 0x888F969D, 0xA4ABB2B9,
    0xC0C7CED5, 0xDCE3EAF1, 0xF8FF060D, 0x141B2229,
    0x30373E45, 0x4C535A61, 0x686F767D, 0x848B9299,
    0xA0A7AEB5, 0xBCC3CAD1, 0xD8DFE6ED, 0xF4FB0209,
    0x10171E25, 0x2C333A41, 0x484F565D, 0x646B7279,
)


def _sm4_tau(a: int) -> int:
    return (
        (_SM4_SBOX[(a >> 24) & 0xFF] << 24)
        | (_SM4_SBOX[(a >> 16) & 0xFF] << 16)
        | (_SM4_SBOX[(a >> 8) & 0xFF] << 8)
        | _SM4_SBOX[a & 0xFF]
    )


def _sm4_l(b: int) -> int:
    return b ^ _rotl32(b, 2) ^ _rotl32(b, 10) ^ _rotl32(b, 18) ^ _rotl32(b, 24)


def _sm4_l_prime(b: int) -> int:
    return b ^ _rotl32(b, 13) ^ _rotl32(b, 23)


def _sm4_key_schedule(key: bytes) -> list[int]:
    if len(key) != 16:
        raise ValueError("SM4 密钥必须为 16 字节")
    mk = struct.unpack(">4I", key)
    k = [mk[i] ^ _SM4_FK[i] for i in range(4)]
    rk: list[int] = []
    for i in range(32):
        val = k[i] ^ _sm4_l_prime(_sm4_tau(k[i + 1] ^ k[i + 2] ^ k[i + 3] ^ _SM4_CK[i]))
        k.append(val)
        rk.append(val)
    return rk


def _sm4_crypt_block(block: bytes, rk: list[int]) -> bytes:
    x0, x1, x2, x3 = struct.unpack(">4I", block)
    for i in range(32):
        nxt = x0 ^ _sm4_l(_sm4_tau(x1 ^ x2 ^ x3 ^ rk[i]))
        x0, x1, x2, x3 = x1, x2, x3, nxt
    return struct.pack(">4I", x3, x2, x1, x0)


def sm4_cbc_encrypt(plaintext: bytes, key: bytes, iv: bytes) -> bytes:
    """SM4-CBC + PKCS#7 加密。"""
    if len(iv) != 16:
        raise ValueError("SM4 IV 必须为 16 字节")
    rk = _sm4_key_schedule(key)
    pad_len = 16 - (len(plaintext) % 16)
    data = plaintext + bytes([pad_len]) * pad_len
    out = bytearray()
    prev = iv
    for i in range(0, len(data), 16):
        xored = bytes(a ^ b for a, b in zip(data[i : i + 16], prev))
        enc = _sm4_crypt_block(xored, rk)
        out.extend(enc)
        prev = enc
    return bytes(out)


def sm4_cbc_decrypt(ciphertext: bytes, key: bytes, iv: bytes) -> bytes:
    """SM4-CBC + PKCS#7 解密。"""
    if len(iv) != 16:
        raise ValueError("SM4 IV 必须为 16 字节")
    if not ciphertext or (len(ciphertext) % 16) != 0:
        raise ValueError("SM4 密文长度必须是 16 的正整数倍")
    rk = list(reversed(_sm4_key_schedule(key)))
    out = bytearray()
    prev = iv
    for i in range(0, len(ciphertext), 16):
        blk = ciphertext[i : i + 16]
        dec = _sm4_crypt_block(blk, rk)
        out.extend(bytes(a ^ b for a, b in zip(dec, prev)))
        prev = blk
    pad_len = out[-1]
    if pad_len < 1 or pad_len > 16 or any(b != pad_len for b in out[-pad_len:]):
        raise ValueError("SM4 PKCS#7 填充校验失败")
    return bytes(out[:-pad_len])


# ---------------------------------------------------------------------------
# SM2 (GM/T 0003-2012) - 公钥加密 (C1C3C2, 未压缩 04 前缀)
# ---------------------------------------------------------------------------

_SM2_P = 0xFFFFFFFEFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF00000000FFFFFFFFFFFFFFFF
_SM2_A = 0xFFFFFFFEFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF00000000FFFFFFFFFFFFFFFC
_SM2_B = 0x28E9FA9E9D9F5E344D5A9E4BCF6509A7F39789F515AB8F92DDBCBD414D940E93
_SM2_N = 0xFFFFFFFEFFFFFFFFFFFFFFFFFFFFFFFF7203DF6B21C6052B53BBF40939D54123
_SM2_GX = 0x32C4AE2C1F1981195F9904466A39C9948FE30BBFF2660BE1715A4589334C74C7
_SM2_GY = 0xBC3736A2F4F6779C59BDCEE36B692153D0A9877CC62A474002DF32E52139F0A0


def _ec_add(p1: tuple[int, int] | None, p2: tuple[int, int] | None) -> tuple[int, int] | None:
    if p1 is None:
        return p2
    if p2 is None:
        return p1
    x1, y1 = p1
    x2, y2 = p2
    if x1 == x2:
        if (y1 + y2) % _SM2_P == 0:
            return None
        lam = (3 * x1 * x1 + _SM2_A) * pow((2 * y1) % _SM2_P, _SM2_P - 2, _SM2_P) % _SM2_P
    else:
        lam = (y2 - y1) * pow((x2 - x1) % _SM2_P, _SM2_P - 2, _SM2_P) % _SM2_P
    x3 = (lam * lam - x1 - x2) % _SM2_P
    y3 = (lam * (x1 - x3) - y1) % _SM2_P
    return (x3, y3)


def _ec_mul(k: int, pt: tuple[int, int]) -> tuple[int, int] | None:
    res: tuple[int, int] | None = None
    addend: tuple[int, int] | None = pt
    while k > 0:
        if k & 1:
            res = _ec_add(res, addend)
        addend = _ec_add(addend, addend)
        k >>= 1
    return res


def _sm2_kdf(z: bytes, klen: int) -> bytes:
    ct = 1
    out = bytearray()
    while len(out) < klen:
        out.extend(sm3_hash(z + struct.pack(">I", ct)))
        ct += 1
    return bytes(out[:klen])


def sm2_encrypt_c1c3c2(plaintext: bytes, public_key_hex: str) -> bytes:
    """SM2 公钥加密（C1C3C2 排列，带 0x04 未压缩点前缀，与 sm-crypto v2 协议一致）。"""
    pk = (public_key_hex or "").strip().lower()
    if pk.startswith("04") and len(pk) == 130:
        pk = pk[2:]
    if len(pk) != 128:
        raise ValueError("SM2 公钥长度非法")
    px = int(pk[:64], 16)
    py = int(pk[64:], 16)
    pub_pt = (px, py)
    gen_pt = (_SM2_GX, _SM2_GY)

    for _ in range(16):
        k = int.from_bytes(os.urandom(32), "big") % (_SM2_N - 1) + 1
        c1_pt = _ec_mul(k, gen_pt)
        s_pt = _ec_mul(k, pub_pt)
        if c1_pt is None or s_pt is None:
            continue
        x2_b = s_pt[0].to_bytes(32, "big")
        y2_b = s_pt[1].to_bytes(32, "big")
        t = _sm2_kdf(x2_b + y2_b, len(plaintext))
        if not any(t):
            continue
        c1 = b"\x04" + c1_pt[0].to_bytes(32, "big") + c1_pt[1].to_bytes(32, "big")
        c2 = bytes(a ^ b for a, b in zip(plaintext, t))
        c3 = sm3_hash(x2_b + plaintext + y2_b)
        return c1 + c3 + c2
    raise RuntimeError("SM2 加密随机点生成失败")
