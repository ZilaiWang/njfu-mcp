"""南京林业大学学生收费 / 财务查询适配器（pay.njfu.edu.cn，纯标准库 SM2+SM3+SM4 v2 协议）。"""

from __future__ import annotations

import base64
import gzip
import http.cookiejar
import json
import os
import re
import time
from typing import Any, Optional
import urllib.parse
import urllib.request

from ..auth import EHALL_SERVICE, UiaAuthManager
from ..errors import AuthExpiredError, InvalidArgumentError, SchemaChangedError
from ..http_client import HTTP_TIMEOUT, fetch_url
from ..smcrypto import hmac_sm3, sm2_encrypt_c1c3c2, sm3_hash, sm4_cbc_decrypt, sm4_cbc_encrypt
from .base import CampusAdapter

PAY_ORIGIN = "https://pay.njfu.edu.cn"
PAY_GATEWAY = f"{PAY_ORIGIN}/paygateway"
PAY_CAS_SERVICE = f"{PAY_GATEWAY}/sso.jsp"
PAY_PUBKEY_SALT = "paygateway-sm2-pk-salt-2026"


def _decode_body(body: bytes) -> str:
    if body[:2] == b"\x1f\x8b":
        try:
            body = gzip.decompress(body)
        except OSError:
            pass
    return body.decode("utf-8", "replace")


def verify_pay_pubkey(pubkey_hex: str, sign_hex: str) -> bool:
    """校验 /paygateway/getPublicKey 返回的 SM3 公钥签名。"""
    if not pubkey_hex or not sign_hex:
        return False
    expected = sm3_hash((pubkey_hex + PAY_PUBKEY_SALT).encode("utf-8")).hex()
    return expected.lower() == sign_hex.strip().lower()


def seal_pay_v2_request(
    payload_obj: dict[str, Any],
    session_key: bytes,
    *,
    pubkey_hex: Optional[str] = None,
) -> str:
    """将 JSON 载荷封装为 paygateway v2 协议 Base64 请求体。"""
    if len(session_key) != 32:
        raise ValueError("session_key 必须为 32 字节")
    enc_key, mac_key = session_key[:16], session_key[16:]
    iv = os.urandom(16)
    raw_json = json.dumps(payload_obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ct = sm4_cbc_encrypt(raw_json, enc_key, iv)
    mac = hmac_sm3(mac_key, iv + ct)
    if pubkey_hex:
        enc_k = sm2_encrypt_c1c3c2(session_key, pubkey_hex)
        blob = len(enc_k).to_bytes(2, "big") + enc_k + iv + mac + ct
    else:
        blob = iv + mac + ct
    return base64.b64encode(blob).decode("ascii")


def open_pay_v2_response(resp_text: str, session_key: bytes) -> dict[str, Any]:
    """解包 paygateway v2 响应（兼容明文 JSON 与加密 Base64 响应）。"""
    text = (resp_text or "").strip()
    if not text:
        raise SchemaChangedError("学生收费平台返回空响应", system="pay")
    if text.startswith("{"):
        try:
            obj = json.loads(text)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError as e:
            raise SchemaChangedError("学生收费平台明文响应非合法 JSON", system="pay") from e

    try:
        raw = base64.b64decode(text)
    except Exception as e:
        raise SchemaChangedError("学生收费平台响应 Base64 解码失败", system="pay") from e
    if len(raw) < 64:
        raise SchemaChangedError("学生收费平台密文长度不足", system="pay")

    enc_key, mac_key = session_key[:16], session_key[16:]
    iv, mac, ct = raw[:16], raw[16:48], raw[48:]
    if hmac_sm3(mac_key, iv + ct) != mac:
        raise SchemaChangedError("学生收费平台响应 HMAC-SM3 校验失败", system="pay")
    try:
        plain = sm4_cbc_decrypt(ct, enc_key, iv).decode("utf-8", "replace")
        obj = json.loads(plain)
    except Exception as e:
        raise SchemaChangedError("学生收费平台响应解密或 JSON 解析失败", system="pay") from e
    if not isinstance(obj, dict):
        raise SchemaChangedError("学生收费平台响应结构异常", system="pay")
    return obj


def _mask_user_info(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    return {
        "userId": str(raw.get("userid") or "").strip(),
        "name": str(raw.get("username") or "").strip(),
        "college": str(raw.get("collegename") or "").strip(),
        "className": str(raw.get("dname") or "").strip(),
        "bankCardMasked": str(raw.get("card1") or "").strip(),
        "idCardMasked": str(raw.get("idcrad") or "").strip(),
        "phone": str(raw.get("phone") or "").strip(),
        "email": str(raw.get("email") or "").strip(),
    }


def _normalize_fee_items(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        out.append(
            {
                "id": item.get("id") or item.get("feeId") or item.get("orderNo") or item.get("seq"),
                "year": item.get("year") or item.get("xn") or item.get("chargeYear") or "",
                "name": str(item.get("feeName") or item.get("itemName") or item.get("name") or "").strip(),
                "amount": item.get("amount") or item.get("money") or item.get("yingjiao") or item.get("totalFee"),
                "paid": item.get("paid") or item.get("shijiao") or item.get("paidFee"),
                "unpaid": item.get("unpaid") or item.get("qianfei") or item.get("waitFee"),
                "status": str(item.get("status") or item.get("payStatus") or "").strip(),
                "raw": item,
            }
        )
    return out


class PayAdapter(CampusAdapter):
    """学生收费 / 财务缴费查询只读适配器（学费、住宿费、医保等应缴项、账单与个人信息）。"""

    system_id = "pay"
    origin = PAY_ORIGIN
    domain = "pay.njfu.edu.cn"
    service_url = EHALL_SERVICE
    requires_intranet = False

    def __init__(self, auth: UiaAuthManager, *, opener_factory=None) -> None:
        super().__init__(auth, origin=PAY_ORIGIN, service_url=EHALL_SERVICE, opener_factory=opener_factory)
        self._token: str = ""
        self._token_exp: float = 0.0
        self._session_key: bytes = b""

    def _clear_session(self) -> None:
        self._token = ""
        self._token_exp = 0.0
        self._session_key = b""

    def _post_v2(
        self,
        op: urllib.request.OpenerDirector,
        path: str,
        payload_obj: dict[str, Any],
        *,
        session_key: bytes,
        token: str = "",
        pubkey_hex: Optional[str] = None,
    ) -> dict[str, Any]:
        b64_body = seal_pay_v2_request(payload_obj, session_key, pubkey_hex=pubkey_hex)
        hdrs = {
            "Content-Type": "application/json;charset=utf-8",
            "Accept": "application/json",
            "X-Crypto-Version": "v2",
            "X-Timestamp": str(int(time.time())),
            "X-Nonce": os.urandom(16).hex(),
        }
        if token:
            hdrs["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(
            f"{PAY_GATEWAY}{path}",
            data=b64_body.encode("ascii"),
            headers=hdrs,
            method="POST",
        )
        res = fetch_url(op, req, timeout=HTTP_TIMEOUT, system="pay", check_maintenance=False)
        if res.status in (401, 403):
            self._clear_session()
            raise AuthExpiredError("学生收费平台会话令牌已失效", system="pay")
        return open_pay_v2_response(_decode_body(res.body), session_key)

    def _ensure_login(self, jar: http.cookiejar.CookieJar) -> tuple[str, bytes]:
        if self._token and self._session_key and (self._token_exp - 90.0) > time.time():
            return self._token, self._session_key

        op = self._opener_factory(jar, follow_redirects=True)
        r_pk = fetch_url(
            op,
            urllib.request.Request(f"{PAY_GATEWAY}/getPublicKey", headers={"Accept": "application/json"}),
            timeout=HTTP_TIMEOUT,
            system="pay",
            check_maintenance=False,
        )
        try:
            pk_obj = json.loads(_decode_body(r_pk.body))
        except json.JSONDecodeError as e:
            raise SchemaChangedError("学生收费平台公钥接口未返回合法 JSON", system="pay") from e
        pub = str(pk_obj.get("data") or "").strip()
        sig = str(pk_obj.get("sign") or "").strip()
        if not verify_pay_pubkey(pub, sig):
            raise SchemaChangedError("学生收费平台 SM2 公钥签名校验失败", system="pay")

        cas_url = "https://uia.njfu.edu.cn/authserver/login?service=" + urllib.parse.quote(PAY_CAS_SERVICE, safe="")
        r_cas = fetch_url(op, cas_url, timeout=HTTP_TIMEOUT, system="pay", check_maintenance=False)
        m_uuid = re.search(r"ssoUuid=([^&#]+)", r_cas.url)
        if not m_uuid:
            raise AuthExpiredError("学生收费平台统一身份认证未签发 ssoUuid", system="pay")
        sso_uuid = m_uuid.group(1)

        session_key = os.urandom(32)
        login_res = self._post_v2(
            op,
            "/ssoLogin",
            {"ssoUuid": sso_uuid, "openuuid": ""},
            session_key=session_key,
            pubkey_hex=pub,
        )
        tok = str(
            login_res.get("token")
            or ((login_res.get("data") or {}).get("token") if isinstance(login_res.get("data"), dict) else "")
            or ""
        ).strip()
        if login_res.get("code") not in (0, 200) or not tok:
            raise AuthExpiredError(f"学生收费平台登录失败：{login_res.get('msg') or '未签发令牌'}", system="pay")

        self._token = tok
        self._session_key = session_key
        self._token_exp = time.time() + 1500.0
        return tok, session_key

    def query(
        self,
        *,
        scope: str = "all",
        bill_no: str = "",
    ) -> dict[str, Any]:
        """只读查询学生收费与财务信息：all=总览(个人信息+待缴费用) / fees=待缴学杂费 / user=财务绑定信息 / bill=按单号查账单明细。"""
        valid = ("all", "fees", "user", "bill")
        if scope not in valid:
            raise InvalidArgumentError("scope 仅支持 " + " / ".join(valid))
        if scope == "bill" and not (bill_no or "").strip():
            raise InvalidArgumentError("scope=bill 时必须提供 bill_no（订单/账单单号）")

        def action(jar: http.cookiejar.CookieJar) -> dict[str, Any]:
            tok, sk = self._ensure_login(jar)
            op = self._opener_factory(jar, follow_redirects=True)
            out: dict[str, Any] = {"scope": scope}

            if scope in ("all", "user"):
                u_res = self._post_v2(op, "/query/getUser", {}, session_key=sk, token=tok)
                if u_res.get("code") in (0, 200):
                    out["user"] = _mask_user_info(u_res.get("data"))
                else:
                    out["user"] = {}
                    out["userMessage"] = str(u_res.get("msg") or "")

            if scope in ("all", "fees"):
                if scope == "all":
                    time.sleep(0.15)
                f_res = self._post_v2(op, "/query/userfee", {}, session_key=sk, token=tok)
                if f_res.get("code") in (0, 200):
                    items = _normalize_fee_items(f_res.get("data"))
                    out["unpaidCount"] = len(items)
                    out["unpaidFees"] = items
                    out["hasUnpaidFees"] = len(items) > 0
                else:
                    out["unpaidCount"] = 0
                    out["unpaidFees"] = []
                    out["hasUnpaidFees"] = False
                    out["feeMessage"] = str(f_res.get("msg") or "")

            if scope == "bill":
                b_res = self._post_v2(
                    op,
                    "/query/queryBill",
                    {"orderNo": bill_no.strip(), "billNo": bill_no.strip(), "seq": bill_no.strip()},
                    session_key=sk,
                    token=tok,
                )
                out["billNo"] = bill_no.strip()
                out["code"] = b_res.get("code")
                out["message"] = str(b_res.get("msg") or "")
                out["bill"] = b_res.get("data")

            return self.envelope(**out)

        return self.authenticated(action)
