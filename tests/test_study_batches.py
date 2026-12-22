"""完全离线。用合成学期、临时 SQLite 和虚拟等待验证分批，不使用真实账号。"""

from datetime import date, timedelta
import io
import json
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from njfu_mcp.adapters import seat_history
from njfu_mcp.adapters.libseat import LibseatAdapter, OPERATIONS
from njfu_mcp.config import get_paths
from njfu_mcp.errors import InvalidArgumentError, MaintenanceError, NjfuError, NetworkError
from njfu_mcp.server import NjfuMcpServer
from njfu_mcp.service import CampusService
from njfu_mcp.study_sync import study_request


TERM = {"source": "online", "dateFrom": "2000-01-01", "dateTo": "2000-06-30"}


class BatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.count = 123
        self.changed = set()
        self.fail = self.bad = self.limit = None
        self.lists, self.details, self.messages = [], [], []
        self.pause = self.use(patch("njfu_mcp.study_sync.time.sleep"))
        self.use(patch("njfu_mcp.adapters.libseat.build_opener"))
        self.use(patch("njfu_mcp.adapters.libseat.fetch_url", side_effect=self.synthetic))
        self.use(patch("socket.socket.connect", side_effect=AssertionError("禁止联网")))
        self.restart()

    def use(self, guard):
        self.addCleanup(guard.stop)
        return guard.start()

    def restart(self):
        self.adapter = LibseatAdapter(Mock(paths=get_paths(self.root)))
        self.adapter._ensure_session = self.session
        self.service = CampusService(libseat=self.adapter)

    def session(self, jar):
        self.adapter._accept_user({"accNo": "offline-example"})
        return "https://example.invalid"

    def synthetic(self, opener, request, **kwargs):
        url = urlsplit(request.full_url)
        self.assertEqual(url.hostname, "example.invalid")
        self.assertEqual(request.get_method(), "GET")
        query = parse_qs(url.query)
        if url.path.endswith(OPERATIONS):
            number = int(query["resvId"][0])
            self.details.append(number)
            if number == self.limit:
                if isinstance(self.fail, Exception):
                    raise self.fail
                return Mock(status=self.fail[0], text=json.dumps({"code": self.fail[1]}))
            day = date(2000, 1, 1) + timedelta(days=number - 1)
            events = [(0, 4), (10, 8), (15, 16), (40, 32)]
            if number == self.bad:
                events.pop(2)
            rows = [dict(resvId=number, consoleKind=4 if k == 32 else 8, classKind=8, kind=k,
                         createTime=f"{day} 09:{minute:02}:00") for minute, k in events]
            count = len(rows)
        else:
            self.assertTrue(url.path.endswith("/reserve/resvInfo"))
            page = int(query["page"][0])
            self.lists.append(page)
            start = (page - 1) * 50 + 1
            count = self.count
            rows = [dict(appAccNo="offline-example", resvId=i, resvStatus=128,
                         gmtModified=2 if i in self.changed else 1)
                    for i in range(start, min(count + 1, start + 50))]
        return Mock(status=200, text=json.dumps(dict(code=0, data=rows, count=count)))

    def query(self, *, resume=False, batches=15):
        args = {"resume": True} if resume else TERM
        self.lists.clear()
        self.details.clear()
        # 仅测试进程的模拟传输可连续运行。真实 MCP 不接受批数参数。
        with patch.object(seat_history, "MAX_BATCHES", batches):
            return self.service.call("njfu_seat_status", args)["studyStats"]

    def test_semester_once_then_zero_detail_requests(self):
        first = self.query()
        self.assertEqual(self.lists, [1, 2, 3])
        self.assertEqual(self.details, list(range(1, 124)))
        self.assertEqual(first["batchesRead"], 13)
        self.assertEqual(first["recorded"]["minutes"], 123 * 35)
        self.assertEqual(first["recorded"]["awayMinutes"], 123 * 5)
        self.assertEqual(first["coveragePercent"], 100)
        self.assertTrue(first["detailsComplete"])
        waits = [call.args[0] for call in self.pause.call_args_list]
        self.assertEqual(waits.count(1), 125)
        self.assertEqual(waits.count(5), 12)
        self.restart()
        second = self.query()
        self.assertEqual(second["cacheHits"], 123)
        self.assertEqual(self.details, [])
        self.assertEqual(self.lists, [1, 2, 3])
        self.assertEqual(second["recorded"], first["recorded"])
        self.changed.add(61)
        self.assertEqual(self.query()["cacheHits"], 122)
        self.assertEqual(self.details, [61])

    def test_production_cap_and_no_external_override(self):
        self.assertEqual(seat_history.MAX_BATCHES, 1)
        for key in ("autoSync", "maxBatches", "batchSize", "delay"):
            with self.assertRaises(InvalidArgumentError):
                self.service.call("njfu_seat_status", {**TERM, key: 20})
        first = self.service.call("njfu_seat_status", TERM)["studyStats"]
        self.assertEqual(len(self.details), 10)
        self.assertFalse(first["detailsComplete"])
        self.assertEqual(first["missingReservations"], 113)
        self.assertEqual(self.query(resume=True, batches=2)["missingReservations"], 93)
        self.assertEqual(self.details, list(range(11, 31)))

    def test_identical_calls_advance_cache_and_annotations_disclose_it(self):
        self.count = 25
        first = self.service.call("njfu_seat_status", TERM)["studyStats"]
        second = self.service.call("njfu_seat_status", TERM)["studyStats"]
        self.assertEqual((first["verifiedReservations"], second["verifiedReservations"]), (10, 20))
        self.assertEqual(self.details, list(range(1, 21)))
        result = NjfuMcpServer(service=self.service).handle_message({"method": "tools/list", "id": 1})
        hints = {t["name"]: t["annotations"] for t in result["result"]["tools"]}
        for key in ("readOnlyHint", "idempotentHint"):
            with self.subTest(key=key):
                self.assertTrue(hints["njfu_seat_rooms"][key])
                self.assertFalse(hints["njfu_seat_status"][key])
        self.assertFalse(hints["njfu_seat_status"]["destructiveHint"])

    def test_no_retry_and_explicit_resume(self):
        self.count = 25
        self.limit = 12
        root = self.root
        for index, (self.fail, kind) in enumerate([((401, 0), "auth_expired"), ((403, 0), "auth_expired"),
                                ((302, 0), "auth_expired"), ((200, 300), "auth_expired"),
                                ((429, 0), "rate_limited"), ((200, 429), "rate_limited"),
                                (MaintenanceError("限制", http_status=429), "rate_limited"),
                                (NetworkError("断网"), "network_error")]):
            self.root = root / str(index)
            self.restart()
            with self.subTest(reason=self.fail), self.assertRaises(NjfuError) as error:
                self.query()
            self.assertEqual(error.exception.kind, kind)
            self.assertFalse(error.exception.retryable)
            self.assertEqual(self.details, list(range(1, 13)))
        self.restart()
        self.limit = None
        final = self.query(resume=True)
        self.assertEqual(final["cacheHits"], 11)
        self.assertTrue(final["detailsComplete"])
        self.assertCountEqual(self.details, list(range(12, 26)))

    def test_incomplete_list_and_abnormal_record_stop(self):
        self.count = 501
        partial = self.query()
        self.assertEqual(partial["stopReason"], "unconfirmedScope")
        self.assertEqual(self.details, [])
        self.count = 25
        self.bad = 11
        partial = self.query()
        self.assertEqual(partial["verifiedReservations"], 10)
        self.assertEqual(partial["missingReservations"], 15)
        self.assertFalse(partial["detailsComplete"])
        self.assertEqual(self.details, list(range(1, 12)))
        self.assertTrue(partial["stopReason"])

    def test_cancel_during_batch_pause_then_resume(self):
        self.count = 25
        cancel = Mock()
        cancel.is_set.return_value = False
        cancel.wait.side_effect = lambda delay: delay == 5
        with study_request(cancel, self.messages.append), self.assertRaises(NjfuError) as err:
            self.query()
        self.assertEqual(err.exception.kind, "cancelled")
        self.assertEqual(self.details, list(range(1, 11)))
        self.assertIn("第 2 批", self.messages[-1])
        self.restart()
        self.assertTrue(self.query(resume=True)["detailsComplete"])
        self.assertEqual(self.details, list(range(11, 26)))

    def test_one_stdio_request_progress_and_result(self):
        self.count = 21
        done = Event()

        class Output(io.StringIO):
            def write(self, line):
                result = super().write(line)
                if "result" in json.loads(line):
                    done.set()
                return result

        def stdin():
            yield json.dumps({"id": 9, "method": "tools/call", "params": {
                "name": "njfu_seat_status", "arguments": TERM, "_meta": {"progressToken": "test"}}})
            yield json.dumps({"method": "notifications/cancelled", "params": {"requestId": 8}})
            self.assertTrue(done.wait(10))

        out = Output()
        virtual = Event()
        virtual.wait = Mock(return_value=False)
        with patch("njfu_mcp.server.Event", return_value=virtual), patch("signal.signal"), \
                patch.object(seat_history, "MAX_BATCHES", 3):
            NjfuMcpServer(service=self.service).serve_stdio(stdin(), out)
        messages = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual(messages[-1]["id"], 9)
        result = json.loads(messages[-1]["result"]["content"][0]["text"])["studyStats"]
        self.assertEqual(result["batchesRead"], 3)
        self.assertEqual(result["verifiedReservations"], 21)
        self.assertEqual(result["missingReservations"], 0)
        self.assertEqual([m["params"]["progress"] for m in messages[:-1]], list(range(1, len(messages))))
        self.assertEqual(messages[-2]["params"]["message"], result["coverageSummary"])

    def test_stdio_progress_cancel_in_flight_and_resume(self):
        self.count = 12
        started, release = Event(), Event()
        original = self.synthetic

        def blocking(opener, request, **kwargs):
            response = original(opener, request, **kwargs)
            if self.details == [1]:
                started.set()
                release.wait(4)
            return response

        def stdin():
            yield json.dumps({"id": 7, "method": "tools/call", "params": {
                "name": "njfu_seat_status", "arguments": TERM, "_meta": {"progressToken": 0}}})
            self.assertTrue(started.wait(4))
            yield json.dumps({"method": "notifications/cancelled", "params": {"requestId": 7}})
            self.assertTrue(cancel.is_set())
            release.set()
            yield json.dumps({"method": "ping", "id": 8})

        out = io.StringIO()
        cancel = Event()
        with patch("njfu_mcp.adapters.libseat.fetch_url", side_effect=blocking), patch("signal.signal"), \
                patch("njfu_mcp.server.Event", return_value=cancel):
            NjfuMcpServer(service=self.service).serve_stdio(stdin(), out)
        messages = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual(messages[-1]["id"], 8)
        self.assertTrue(all(m["method"] == "notifications/progress" for m in messages[:-1]))
        self.assertEqual(messages[0]["params"]["progressToken"], 0)
        self.assertNotIn("offline-example", out.getvalue())
        self.assertEqual(self.details, [1])
        self.assertTrue(self.query(resume=True)["detailsComplete"])
