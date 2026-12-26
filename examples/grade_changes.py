"""单账号成绩提醒示例。运行本模块只使用模拟数据。"""

from __future__ import annotations

from unittest.mock import Mock

from njfu_mcp import NjfuClient


class GradeTracker:
    def __init__(self) -> None:
        self.seen: dict[str, set[tuple[str, str]]] = {}

    def check(self, client: NjfuClient, semester: str) -> None:
        """每学期首次成功查询只建基线。查询异常交给调用方处理。"""
        if not semester.strip():
            raise ValueError("请指定学期")
        result = client.grades(semester=semester)
        rows = result.get("items")
        if (result.get("ok") is not True or result.get("kind") != "course"
                or not isinstance(rows, list) or result.get("count") != len(rows)
                or not {"开课学期", "课程编号", "成绩"}.issubset(result.get("columns") or [])):
            raise ValueError("无法确认课程成绩表结构")

        # 整批校验后再更新；缺行或空表不撤销已有记录。
        current = set()
        for row in rows:
            if row.get("开课学期") != semester:
                raise ValueError("成绩学期不匹配")
            code = row["课程编号"].strip()
            score = row["成绩"].strip()
            if not code:
                raise ValueError("缺少课程编号")
            if score:
                current.add((code, score))

        previous = self.seen.setdefault(semester, current)
        # 按课程编号和成绩文本去重；恢复到已见分数时不重复提醒。
        changes = current - previous
        if changes:
            known = {code for code, _ in previous}
            added = sum(code not in known for code, _ in changes)
            print(f"模拟通知：新增 {added} 条，更正 {len(changes) - added} 条")
            previous.update(changes)


if __name__ == "__main__":
    term = "2025-2026-1"
    tracker = GradeTracker()
    demo = Mock(spec=NjfuClient)
    for scores in (["80"], ["80", "优"], ["85", "优"], ["85", "优"]):
        demo.grades.return_value = {
            "ok": True, "kind": "course", "count": len(scores),
            "columns": ["开课学期", "课程编号", "成绩"],
            "items": [
                {"开课学期": term, "课程编号": f"C{i}", "成绩": score}
                for i, score in enumerate(scores)
            ],
        }
        tracker.check(demo, term)
