"""MCP JSON-RPC 2.0 协议层（STDIO 传输与通用消息分发）。"""

from __future__ import annotations

import json
import signal
import sys
from threading import Event, Lock, Thread
from typing import Any, IO, Optional

from . import SERVER_NAME, SERVER_TITLE, __version__
from .adapters.ehall import EhallAdapter
from .adapters.jwxt import JwxtAdapter
from .auth import UiaAuthManager
from .config import ConfigPaths
from .errors import NjfuError, redact_secrets
from .service import CampusService, TOOL_BY_NAME, TOOLS
from .study_sync import study_request

SUPPORTED_PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")

INSTRUCTIONS = (
    "南京林业大学 MCP（教务查询、一卡通余额与账单、通知公告、智慧学工请假全流程、图书借阅、图书馆余座与学习统计、淮安羽毛球预约、白马班车预约）。"
    "图书馆座位仅支持余座汇总与本人统计。online 按操作明细扣暂离，list 仅估算未扣暂离时长。每次学习统计都要展示 coverageSummary 中的预约总数、已核验数、缺失数和覆盖率，按记录和估算分开报告。范围不覆盖完整学期、总数未知、truncated 为真或 detailsComplete 为假时绝不能报告完整学期总时长。只在本人要求时续查、刷新或复核。"
    "排障先调 njfu_status。首次或换设备需短信时，调 njfu_login_begin 发短信再用 njfu_login_verify(code) 自动信任本机。"
    "请假、销假、续借、场馆与班车预约等写操作默认 dryRun=true 先核对不提交，待用户确认后再传 dryRun=false 执行；回复用户时请用自然口语，勿提及 dryRun/预演/校验等内部术语。"
    "遇 credential_invalid/circuit_open/maintenance 勿重试；rate_limited 稍后再试。"
)


class NjfuMcpServer:
    """无外部依赖的 MCP JSON-RPC 2.0 stdio 服务端。"""

    def __init__(
        self,
        *,
        service: Optional[CampusService] = None,
        paths: Optional[ConfigPaths] = None,
        auth: Optional[UiaAuthManager] = None,
        jwxt: Optional[JwxtAdapter] = None,
        ehall: Optional[EhallAdapter] = None,
    ) -> None:
        self.service = service or CampusService(paths=paths, auth=auth, jwxt=jwxt, ehall=ehall)

    def call_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        return self.service.call(name, args)

    def handle_message(self, msg: Any) -> Optional[dict[str, Any]]:
        if not isinstance(msg, dict):
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}

        req_id = msg.get("id")
        has_id = "id" in msg and req_id is not None
        method = msg.get("method")
        params = msg.get("params") or {}

        if not isinstance(method, str):
            if "result" in msg or "error" in msg:
                return None
            return {
                "jsonrpc": "2.0",
                "id": req_id if has_id else None,
                "error": {"code": -32600, "message": "Invalid Request: missing method"},
            }

        if method == "initialize":
            asked = params.get("protocolVersion") if isinstance(params, dict) else None
            proto = asked if asked in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[0]
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": proto,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": SERVER_NAME, "title": SERVER_TITLE, "version": __version__},
                    "instructions": INSTRUCTIONS,
                },
            }

        if method.startswith("notifications/"):
            return None

        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}

        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}

        if method == "tools/call":
            if not isinstance(params, dict) or not isinstance(params.get("name"), str):
                return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": "Invalid params: name must be string"}}
            name = params["name"]
            if name not in TOOL_BY_NAME:
                return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": f"Unknown tool: {name}"}}
            try:
                payload = self.service.call(name, params.get("arguments"))
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=1)}],
                        "isError": False,
                    },
                }
            except NjfuError as e:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(e.to_dict(tool=name), ensure_ascii=False, indent=1)}],
                        "isError": True,
                    },
                }
            except Exception as e:
                err_payload = {
                    "ok": False,
                    "error": {
                        "kind": "internal_error",
                        "message": redact_secrets(f"{type(e).__name__}: {e}"),
                        "retryable": False,
                        "tool": name,
                    },
                }
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(err_payload, ensure_ascii=False, indent=1)}],
                        "isError": True,
                    },
                }

        if has_id:
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}
        return None

    @staticmethod
    def _write_json(stdout: IO[str], payload: dict[str, Any]) -> bool:
        try:
            stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
            stdout.flush()
            return True
        except BrokenPipeError:
            return False

    def serve_stdio(self, stdin: IO[str] = sys.stdin, stdout: IO[str] = sys.stdout) -> int:
        stop = False
        worker = None
        active_id = None
        cancel = Event()
        output = Lock()

        def send(payload):
            with output:
                return self._write_json(stdout, payload)

        def run_study(request, cancelled):
            # 只有输入循环与统计线程并行。所有学校查询仍在同一线程串行执行。
            meta = request["params"].get("_meta")
            token = meta.get("progressToken") if isinstance(meta, dict) else None
            step = 0

            def progress(message):
                nonlocal step
                if type(token) not in (int, float, str):
                    return
                step += 1
                if not send({"jsonrpc": "2.0", "method": "notifications/progress",
                             "params": {"progressToken": token, "progress": step, "message": message}}):
                    cancelled.set()

            with study_request(cancelled, progress):
                response = self.handle_message(request)
            if response is not None and not cancelled.is_set():
                send(response)

        def _on_signal(_signum: int, _frame: Any) -> None:
            nonlocal stop
            stop = True
            cancel.set()

        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                signal.signal(sig, _on_signal)
            except (ValueError, OSError):
                pass

        for line in stdin:
            if stop:
                break
            raw = line.strip()
            if not raw:
                continue
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                if not send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}):
                    break
                continue
            if isinstance(msg, dict):
                params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
                if msg.get("method") == "notifications/cancelled":
                    if params.get("requestId") == active_id:
                        cancel.set()
                    continue
                if msg.get("method") == "tools/call":
                    if worker and worker.is_alive():
                        send({"jsonrpc": "2.0", "id": msg.get("id"),
                              "error": {"code": -32000, "message": "学习统计正在运行，请等待或取消本次统计"}})
                        continue
                    args = params.get("arguments") or {}
                    if (params.get("name") == "njfu_seat_status" and msg.get("id") is not None
                            and isinstance(args, dict) and args.get("source") not in ("browser", "local")):
                        active_id = msg["id"]
                        cancel = Event()
                        worker = Thread(target=run_study, args=(msg, cancel))
                        worker.start()
                        continue
            resp = self.handle_message(msg)
            if resp is not None:
                if not send(resp):
                    break
        if worker:
            cancel.set()
            worker.join()
        return 0
