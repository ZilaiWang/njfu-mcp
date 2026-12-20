"""RSA 加密测试：与南林 uia.njfu.edu.cn 线上 security.js 对拍的固定测试向量。"""

from __future__ import annotations

import unittest

from njfu_mcp.rsa_uia import (
    DEFAULT_EXPONENT_HEX,
    DEFAULT_MODULUS_HEX,
    encrypt_password,
    extract_keypair_from_js,
)


class TestRsaUia(unittest.TestCase):
    def test_known_vectors_match_live_security_js(self) -> None:
        # 这些前缀与长度已通过 Node.js 运行真实 security.js 逐字节对拍验证
        c1 = encrypt_password("a")
        self.assertEqual(len(c1), 256)
        self.assertTrue(c1.startswith("325329102024a64bf54c9eb4"))

        c6 = encrypt_password("123456")
        self.assertEqual(len(c6), 256)
        self.assertTrue(c6.startswith("48fec396118db1fa3438c129"))

        cspec = encrypt_password("P@ssw0rd!#%&*()_+-=")
        self.assertEqual(len(cspec), 256)
        self.assertTrue(cspec.startswith("769d5190516bf9709464ceba"))

    def test_chunk_boundaries(self) -> None:
        # 1024-bit 公钥 chunkSize = 126
        self.assertEqual(len(encrypt_password("x" * 125).split(" ")), 1)
        self.assertEqual(len(encrypt_password("x" * 126).split(" ")), 1)
        self.assertEqual(len(encrypt_password("x" * 127).split(" ")), 2)
        self.assertEqual(len(encrypt_password("x" * 255).split(" ")), 3)

    def test_empty_password_raises(self) -> None:
        with self.assertRaises(ValueError):
            encrypt_password("")

    def test_extract_keypair_from_js(self) -> None:
        snippet = f'var key = RSAUtils.getKeyPair("{DEFAULT_EXPONENT_HEX}", \'\', "{DEFAULT_MODULUS_HEX}");'
        self.assertEqual(extract_keypair_from_js(snippet), (DEFAULT_EXPONENT_HEX, DEFAULT_MODULUS_HEX))
        self.assertIsNone(extract_keypair_from_js("var x = 1;"))


if __name__ == "__main__":
    unittest.main()
