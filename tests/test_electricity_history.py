import unittest

from examples.electricity_history import MeterHistory
from njfu_mcp.adapters.icard import parse_electricity_reading


class ElectricityHistoryTest(unittest.TestCase):
    def test_threshold_recovery_and_missing_data(self):
        history = MeterHistory("demo", "A", threshold=10)

        def observe(info):
            parsed = parse_electricity_reading({"code": 200, "map": {"showData": {"信息": info}}})
            return history.observe({
                "ok": True, "mode": "reading", "fetchedAt": "2026-01-01T08:00:00+08:00",
                "readings": [{"feeitemid": "demo", "building": "A", **parsed}],
            })

        self.assertIsNone(history.observe({"ok": False}))
        self.assertIsNone(observe("余额：5元"))
        self.assertEqual(history.summary(), "暂无有效读数")
        self.assertIn("10 度", observe("剩余电量10度"))
        self.assertIsNone(history.observe({"ok": False}))
        self.assertIsNone(observe("剩余电量8度"))
        self.assertIsNone(observe("剩余电量12度"))
        self.assertIn("0 度", observe("剩余电量0度"))
        self.assertEqual(history.summary(), "4 次有效采集，最低余量 0 度，平均余量 7.50 度，最近余量 0 度")

    def test_same_fee_item_different_meters(self):
        light = MeterHistory("demo", "A照明", threshold=5)
        ac = MeterHistory("demo", "A空调", threshold=10)
        result = {
            "ok": True, "mode": "reading", "fetchedAt": "2026-01-01T08:00:00+08:00",
            "readings": [
                {"feeitemid": "demo", "building": "A照明", "found": True, "remainingKwh": 6},
                {"feeitemid": "demo", "building": "A空调", "found": True, "remainingKwh": 7},
            ],
        }
        self.assertIsNone(light.observe(result))
        self.assertIn("7 度", ac.observe(result))
        for fields in ({"found": False}, {"remainingKwh": float("nan")}, {"remainingKwh": float("inf")}):
            row = {**result["readings"][0], **fields}
            self.assertIsNone(light.observe({**result, "readings": [row]}))
        result["readings"].append(result["readings"][0])
        self.assertIsNone(light.observe(result))
        self.assertEqual(len(light.samples), 1)
