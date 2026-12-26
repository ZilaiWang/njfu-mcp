"""定时运行的单用户 SDK 示例。仅写本地文件，不对外监听。"""

import argparse
import hashlib
import os
import re
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from njfu_mcp import NjfuClient

CHINA = timezone(timedelta(hours=8))
# 示例作息，使用前按校区调整。
START = "08:00 08:55 10:00 10:55 14:00 14:50 15:55 16:45 18:30 19:20 20:15 21:05".split()


def courses(client, term, teaching_days):
    calendar = client.calendar(semester=term)
    if calendar["semester"] != term:
        raise ValueError("学期不匹配")
    weeks = {w["week"]: w for w in calendar["weeks"]}
    for row in client.schedule(semester=term)["courses"]:
        first, last = map(int, row["classPeriod"].split("-"))
        weekday = row["weekday"]
        if not (1 <= first <= last <= len(START) and 1 <= weekday <= 7 and row["classWeek"]):
            raise ValueError("课表信息不完整")
        for number in row["classWeek"]:
            week = weeks[number]
            start = date.fromisoformat(week["startDate"])
            day = start + timedelta(days=(weekday - start.isoweekday()) % 7)
            if day > date.fromisoformat(week["endDate"]):
                raise ValueError("周历不完整")
            for actual in teaching_days(day):
                begin = datetime.fromisoformat(f"{actual}T{START[first - 1]}")
                end = datetime.fromisoformat(f"{actual}T{START[last - 1]}") + timedelta(minutes=45)
                yield row["courseName"], begin, end, row.get("classroom", "")


def exams(client, term):
    data = client.exams(semester=term)
    if data["sessionCount"] > 12:  # SDK 至多读取前 12 批
        raise ValueError("考试批次未读全")
    for row in data["items"]:
        text = row.get("考试日期", "") + " " + row["考试时间"]
        day = re.search(r"\d{4}-\d{1,2}-\d{1,2}", text)
        times = re.search(r"(\d{1,2}:\d{2})\s*[-~至—－]\s*(\d{1,2}:\d{2})", text)
        if not day or not times:
            raise ValueError("缺少考试日期或起止时间")
        begin, end = [datetime.strptime(day[0] + " " + t, "%Y-%m-%d %H:%M") for t in times.groups()]
        title = row.get("课程名称") or row.get("考试科目", "")
        yield title, begin, end, row.get("考试地点") or row.get("考场", "")


def escape(text):
    text = re.sub(r"[\x00-\x1f\x7f]", " ", text)
    return re.sub(r"([\\;,])", r"\\\1", text)


def fold(line):
    part = bytearray()
    for char in line:
        raw = char.encode()
        if len(part) + len(raw) > 75:
            yield bytes(part)
            part = bytearray(b" ")
        part.extend(raw)
    yield bytes(part)


def utc(value):
    return value.replace(tzinfo=CHINA).astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def refresh(client, term, kind, directory, *, teaching_days=lambda day: [day]):
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//NJFU MCP//Calendar//CN"]
    seen = {}
    if kind not in ("courses", "exams"):
        raise ValueError("未知日历")
    events = courses(client, term, teaching_days) if kind == "courses" else exams(client, term)
    for title, begin, end, room in events:
        if not title.strip() or end <= begin:
            raise ValueError("无效日程")
        uid = hashlib.sha256(f"{term}/{kind}/{begin}/{title}".encode()).hexdigest()
        if uid in seen:
            if seen[uid] != (end, room):
                raise ValueError("日程冲突")
            continue
        seen[uid] = (end, room)
        lines.extend(["BEGIN:VEVENT", f"UID:{uid}@njfu-mcp.invalid", f"DTSTAMP:{stamp}",
                      f"DTSTART:{utc(begin)}", f"DTEND:{utc(end)}",
                      "SUMMARY:" + escape(title), "LOCATION:" + escape(room), "END:VEVENT"])
    if not seen:
        raise ValueError("暂时没有日程")
    lines.append("END:VCALENDAR")
    payload = b"".join(chunk + b"\r\n" for line in lines for chunk in fold(line))
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as tmp:
        path = Path(tmp.name)
        try:
            tmp.write(payload)
            tmp.close()
            os.replace(path, directory / (kind + ".ics"))
        finally:
            path.unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("term")
    parser.add_argument("kind", choices=["courses", "exams"])
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    try:
        refresh(NjfuClient(), args.term, args.kind, args.directory)
    except Exception:
        parser.exit(1, "未更新，请检查登录状态、学期、日程完整性及目录权限。\n")
