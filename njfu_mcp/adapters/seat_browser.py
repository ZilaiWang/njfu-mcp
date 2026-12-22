"""可选的桌面查询。用户自行登录，确认后仅通过可见控件读取本人的操作记录。"""

from __future__ import annotations

from collections import Counter
from datetime import datetime
import re
from urllib.parse import urlsplit
from time import monotonic

from playwright.sync_api import BrowserContext, Error, Locator, Page, sync_playwright
from playwright.sync_api import TimeoutError as PlaywrightTimeout

from ..duration import Event
from ..study_stats import Session, add_coverage, summarize
from .seat_events import complete_session

PORTAL = "https://webvpn.njfu.edu.cn/"
MAX_DETAILS = 10
PERSONAL_URL = "https://libseat.njfu.edu.cn/#/ic/userinfo"
HOME_URL = "https://libseat.njfu.edu.cn/#/ic/home"
DETAIL_COLUMNS = ("操作时间", "操作端", "操作类型", "所属楼层", "所属区域")
LIST_COLUMNS = ("预约编号", "状态", "预约时间")
MAX_PAGES = 5


def route_is(page: Page, url: str) -> bool:
    """限定学校站点与已知路由，允许前端在路由后附加查询参数。"""
    return not page.is_closed() and page.url.split("?", 1)[0].rstrip("/") == url


class PageProblem(Exception):
    """只向界面返回固定说明，不输出可能含身份字段的浏览器错误。"""


def one(locator: Locator, label: str) -> Locator:
    count = locator.count()
    if count != 1:
        raise PageProblem(f"未能唯一定位{label}（匹配 {count} 个）")
    return locator


def read_table(scope: Page | Locator, columns: tuple[str, ...]):
    """兼容普通 HTML 表格和表头、表体分离的 Element 表格。"""
    header = scope.get_by_role("columnheader", name=columns[0], exact=True)
    header.first.wait_for(state="visible")
    table = one(header, "表头").locator(
        "xpath=ancestor::*[self::table or contains(concat(' ',normalize-space(@class),' '),' el-table ')]"
        "[.//tbody][1]"
    )
    names = [s.strip() for s in table.locator("thead th:not(.gutter):visible").all_inner_texts()]
    if any(names.count(name) != 1 for name in columns):
        raise PageProblem("表格字段发生变化")
    indexes = [names.index(name) for name in columns]
    rows = table.locator("tbody > tr:visible")
    result = []
    for row in rows.all():
        cells = row.locator(":scope > td:visible")
        if cells.count() != len(names):
            raise PageProblem("表格列未对齐，请收起展开的详情")
        # 仅访问目标列。不读取整行，尤其不读取学工号/姓名。
        values = tuple(cells.nth(i).inner_text().strip() for i in indexes)
        if not all(values[:3]):
            raise PageProblem("表格包含空字段")
        result.append((row, values))
    return result


def pager(scope: Page | Locator) -> tuple[int, Locator]:
    bar = one(scope.locator(".el-pagination:visible"), "分页栏")
    total = one(bar.locator(".el-pagination__total:visible"), "总条数").inner_text()
    match = re.fullmatch(r"\s*共\s*(\d+)\s*条\s*", total)
    if not match:
        raise PageProblem("无法确认总条数")
    nxt = one(bar.locator("button.btn-next:visible"), "下一页")
    return int(match[1]), nxt


class SeatReader:
    def __init__(self, page: Page, mode: str):
        self.page = page
        self.mode = mode
        self.stage = "检查个人中心"
        page.set_default_timeout(6500)

    def check_route(self):
        if not personal(self.page, self.mode):
            raise PageProblem("未处于个人中心或登录已过期，请重新登录")

    def check(self):
        self.check_route()
        if self.page.get_by_text(re.compile(r"会话已过期|登录已超时|登录过期|登录已失效|重新登录|请先登录|访问受限|操作频繁")).filter(visible=True).count():
            raise PageProblem("登录失效或访问受限，请停止同步并检查页面")

    def ready(self):
        self.check()
        self.page.locator(".el-loading-mask:visible").first.wait_for(state="hidden")
        self.check()

    def select_dates(self, first, last):
        """仅通过日期输入框和搜索按钮查询。控件不支持输入时允许改用手选。"""
        self.stage = "设置日期范围"
        self.ready()
        start = one(self.page.get_by_placeholder("开始日期", exact=True), "开始日期")
        end = one(self.page.get_by_placeholder("结束日期", exact=True), "结束日期")
        wanted = (first.isoformat(), last.isoformat())
        pairs = [(start, wanted[0]), (end, wanted[1])]
        if end.input_value() and wanted[0] > end.input_value():
            pairs.reverse()
        for field, value in pairs:
            if field.input_value() == value:
                continue
            if not field.is_editable():
                raise PageProblem("日期框不可输入，请用网页日历手选")
            field.click()
            field.fill(value)
            field.press("Tab")
            self.page.wait_for_timeout(300)
        self.page.keyboard.press("Escape")
        self.page.wait_for_timeout(400)
        if (start.input_value(), end.input_value()) != wanted:
            raise PageProblem("网页未接受指定日期，请改用网页手选")
        self.stage = "执行个人预约搜索"
        self.check()
        one(self.page.get_by_role("button", name="搜索", exact=True), "搜索").click()
        self.page.wait_for_timeout(1500)
        self.ready()
        if (start.input_value(), end.input_value()) != wanted:
            raise PageProblem("搜索后的日期范围发生变化")
        active = self.page.locator(".el-pagination:visible .el-pager .active:visible")
        if active.count() and active.first.inner_text().strip() != "1":
            raise PageProblem("搜索后未回到第一页，请手动回到第一页")

    def next_page(self, button: Locator):
        # 仅响应本次用户点击，串行且留出页面加载间隔，不自动重试。
        self.page.wait_for_timeout(1800)
        self.check()
        button.click()
        self.page.wait_for_timeout(800)
        self.ready()

    def menu_button(self, more: Locator) -> Locator:
        # 优先使用按钮关联的下拉菜单。只接受可见且确切标为“操作记录”的按钮。
        linked = more.get_attribute("aria-controls") or more.get_attribute("aria-describedby")
        if linked and re.fullmatch(r"dropdown-menu-[\w-]+", linked):
            menu = self.page.locator(f"#{linked}:visible")
        else:
            menu = self.page.locator(".el-dropdown-menu:visible, [role=menu]:visible")
        return menu.locator("button:visible").filter(has_text=re.compile(r"^[\ue000-\uf8ff\s]*操作记录\s*$"))

    def details(self, row: Locator) -> Session:
        self.stage = "打开当前预约的操作记录菜单"
        self.page.wait_for_timeout(1200)
        self.check()
        more = one(row.get_by_role("button", name=re.compile(r"^更多功能\s*[\ue000-\uf8ff]*$")), "更多功能")
        more.hover()
        item = self.menu_button(more)
        # 门户代理页的悬停菜单有时较慢，过早再点击会把刚展开的菜单关掉。
        try:
            item.first.wait_for(state="visible", timeout=1800)
        except PlaywrightTimeout:
            self.check()
            if not item.first.is_visible():
                more.click()
        item.first.wait_for(state="visible")
        self.check()
        one(item, "操作记录").click()
        self.stage = "定位操作记录弹窗"
        dialog = self.page.get_by_role("dialog", name="操作记录", exact=True)
        dialog.wait_for(state="visible")
        self.page.wait_for_timeout(700)
        self.ready()
        self.stage = "读取操作时间及明细分页"
        dialog.get_by_role("columnheader", name="操作时间", exact=True).wait_for()
        total, _ = pager(dialog)
        lines = []
        positions = [set(), set()]
        seen = set()
        for _ in range(MAX_PAGES):
            self.ready()
            rows = read_table(dialog, DETAIL_COLUMNS)
            values = tuple(fields for _, fields in rows)
            if not values or values in seen:
                raise PageProblem("操作明细为空或翻页未更新")
            seen.add(values)
            for fields in values:
                lines.append(fields[:3])
                for bucket, value in zip(positions, fields[3:]):
                    if value and value not in {"-", "--"}:
                        bucket.add(value)
            current_total, nxt = pager(dialog)
            if current_total != total:
                raise PageProblem("操作记录总数变化")
            if nxt.is_disabled():
                break
            if len(seen) == MAX_PAGES:
                raise PageProblem("操作明细超出试读页数")
            self.next_page(nxt)
        if len(lines) != total:
            raise PageProblem("操作明细条数不符，已放弃本条")
        self.check()
        self.stage = "关闭操作记录弹窗"
        one(dialog.get_by_role("button", name=re.compile(r"^关\s*闭$")), "关闭按钮").click()
        dialog.wait_for(state="hidden")
        self.ready()
        if any(len(bucket) > 1 for bucket in positions):
            raise PageProblem("同一预约出现不同位置，已停止")
        events = [Event(datetime.strptime(stamp, "%Y-%m-%d %H:%M"), source, action)
                  for stamp, source, action in lines]
        floor, room = (next(iter(bucket), "") for bucket in positions)
        return complete_session(events, total=total, floor=floor, room=room)

    def collect(self, first, last, limit=MAX_DETAILS):
        self.ready()
        if self.page.get_by_role("dialog").count():
            raise PageProblem("请先关闭弹窗")
        self.select_dates(first, last)
        result, seen = [], set()
        excluded = Counter()
        total, _ = pager(self.page)
        pages = opened = 0
        truncated = False
        while True:
            self.stage = "读取个人预约列表"
            self.ready()
            size, nxt = pager(self.page)
            if total != size:
                raise PageProblem("翻页时总条数变化")
            pages += 1
            rows = read_table(self.page, LIST_COLUMNS)
            for row, (number, status, _) in rows:
                if number in seen:
                    raise PageProblem("重复预约或列表翻页未更新")
                seen.add(number)
                if "违约" in status:
                    excluded["violation"] += 1
                    continue
                if status != "已结束":
                    excluded["otherStatus"] += 1
                    continue
                if not row.get_by_text(number, exact=True).count():
                    raise PageProblem("预约列表已变化")
                opened += 1
                try:
                    session = self.details(row)
                except ValueError:
                    excluded["invalidEvents"] += 1
                else:
                    if not first <= session.spans[0][0].date() <= last:
                        raise PageProblem("实际签到超出筛选范围，请核对网页日期")
                    result.append(session)
                if not row.get_by_text(number, exact=True).count():
                    raise PageProblem("预约列表已变化")
                if opened == limit:
                    break
            if opened == limit or pages == MAX_PAGES:
                truncated = len(seen) < total or not nxt.is_disabled()
                break
            if nxt.is_disabled():
                break
            if not rows:
                raise PageProblem("列表为空但仍有下一页")
            self.next_page(nxt)
        if not truncated and len(seen) != total:
            raise PageProblem("预约条数与列表不符")
        stats = summarize(result, first, last, excluded=excluded)
        stats.update(pagesRead=pages, detailsRead=opened, truncated=truncated,
                     note=("只读取了部分预约，请缩小日期范围。" if truncated else "") +
                          "按网页筛选结果计算，已扣成对暂离，系统结束单列估算。")
        add_coverage(stats, total=total, seen=len(seen), list_complete=not truncated)
        return stats


def personal(page, mode):
    return route_is(page, PERSONAL_URL) if mode == "campus" else seat_route(page, "/ic/userinfo")


SERVICE = "图书馆座位预约"
SEAT_TITLE = "南京林业大学图书馆座位预约系统"
LOGIN_HINT = "请在本次 Edge 会话中手动登录学校 WebVPN，再从融合门户进入图书馆座位预约。"


def official(page: Page) -> bool:
    if page.is_closed():
        return False
    url = urlsplit(page.url)
    return url.scheme == "https" and url.netloc == urlsplit(PORTAL).netloc


def visible(page: Page, text: str):
    return page.get_by_text(text, exact=True).filter(visible=True)


def seat_route(page: Page, route: str) -> bool:
    if not official(page):
        return False
    url = urlsplit(page.url)
    return (url.path.startswith("/webvpn/") and
            url.fragment.split("?", 1)[0].rstrip("/") == route and
            visible(page, SEAT_TITLE).first.is_visible())


def list_ready(page: Page) -> bool:
    return (seat_route(page, "/ic/userinfo") and visible(page, "个人预约").first.is_visible()
            and all(page.get_by_role("columnheader", name=col, exact=True).first.is_visible()
                    for col in LIST_COLUMNS))


def portal_page(context: BrowserContext, timeout: float = 45) -> tuple[Page | None, str]:
    """从已登录的门户、融合门户、详情页或座位页继续。每步只点击一次。"""
    deadline = monotonic() + timeout
    stage = 0
    reason = LOGIN_HINT
    while context.pages and monotonic() < deadline:
        pages = list(reversed(context.pages))
        pages[0].wait_for_timeout(450)
        try:
            allowed = [p for p in reversed(context.pages) if official(p)]
            if not allowed:
                return None, LOGIN_HINT
            for p in allowed:
                if list_ready(p):
                    p.bring_to_front()
                    return p, ""
            # 检查优先级从最靠近目标的页面开始，避免回到上一级重复点击。
            seats = [p for p in allowed if seat_route(p, "/ic/userinfo") or seat_route(p, "/ic/home")]
            if seats:
                seat = seats[0]
                reason = "座位系统尚未显示预约列表，请在该页手动点击个人中心。若登录失效，" + LOGIN_HINT
                if stage < 4 and seat_route(seat, "/ic/home"):
                    # 登录回跳时首页可能先显示空壳。等到标题和菜单稳定。
                    seat.wait_for_timeout(1800)
                    entry = visible(seat, "个人中心")
                    if seat_route(seat, "/ic/home") and entry.count():
                        stage = 4
                        entry.first.click(timeout=5000)
                continue
            if stage >= 3:
                continue
            details = [p for p in allowed if visible(p, SERVICE).count() and
                       visible(p, "在线办理").count() == 1 and p.get_by_text(
                           "为师生使用图书馆座位提供线上预约", exact=True).first.is_visible()]
            if details:
                stage = 3
                reason = "已打开在线办理，未检测到座位系统。请检查空白页、网关超时或登录提示。" + LOGIN_HINT
                visible(details[0], "在线办理").click(timeout=5000)
                continue
            if stage >= 2:
                continue
            hubs = [p for p in allowed if visible(p, SERVICE).count() and
                    (visible(p, "应用中心").count() or visible(p, "我的应用").count())]
            if hubs:
                stage = 2
                reason = "请确认已打开「图书馆座位预约」的详情页，并从该页进入在线办理。"
                visible(hubs[0], SERVICE).first.click(timeout=5000)
                continue
            if stage >= 1:
                continue
            portals = [p for p in allowed if visible(p, "资源访问控制系统").count() and
                       p.get_by_placeholder("请输入网站名称搜索", exact=True).first.is_visible()]
            if portals:
                portal = portals[0]
                stage = 1
                reason = "请从融合门户中打开「图书馆座位预约」。若页面提示登录失效，" + LOGIN_HINT
                entry = visible(portal, "融合门户")
                if not entry.count():
                    search = portal.get_by_placeholder("请输入网站名称搜索", exact=True)
                    search.fill("融合门户")
                    search.press("Enter")
                    entry.first.wait_for(state="visible", timeout=5000)
                entry.first.click(timeout=5000)
        except Error:
            # 跳转时原标签可能自行关闭。仅观察其余标签，不重放点击。
            if not context.pages:
                break
    return None, reason


def personal_page(context, timeout=15):
    """只在本次独立会话内选择已显示个人预约列表的标签页。"""
    deadline = monotonic() + timeout
    navigated = False
    while context.pages and monotonic() < deadline:
        pages = list(reversed(context.pages))
        # 同一会话中两个入口都可能打开个人中心。只用其中一个，优先最近打开的。
        targets = [p for p in pages if route_is(p, PERSONAL_URL)]
        for target in targets:
            title = target.get_by_text("个人预约", exact=True).first
            column = target.get_by_role("columnheader", name="预约编号", exact=True).first
            if title.is_visible() and column.is_visible():
                target.bring_to_front()
                return target, ""
        if not targets and not navigated:
            home = next((p for p in pages if route_is(p, HOME_URL)), None)
            if home:
                # 首页有多个同名菜单，直接访问已知个人中心页面，不依赖菜单个数。
                navigated = True
                home.goto(PERSONAL_URL, wait_until="domcontentloaded", timeout=15000)
                continue
        pages[0].wait_for_timeout(350)
    if any(route_is(p, PERSONAL_URL) for p in context.pages):
        return None, "个人中心已打开，但尚未显示预约列表。请切到「个人预约」，等表头出现后重试。"
    return None, "当前还没有进入个人中心。请完成登录，点击任一「个人中心」入口，等预约列表出现后重试。"


def retry_page(message):
    import tkinter as tk
    from tkinter import messagebox
    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        return messagebox.askretrycancel(
            "等待个人中心", message, parent=root)
    finally:
        root.destroy()


def confirm(first, last, mode, limit):
    import tkinter as tk
    from tkinter import messagebox
    window = tk.Tk()
    window.withdraw()
    window.attributes("-topmost", True)
    entry = "登录 WebVPN，等门户首页加载完成" if mode == "webvpn" else "在新开的 Edge 中正常登录"
    try:
        return messagebox.askokcancel(
            "南林 MCP · 只读统计",
            f"请{entry}，或停在座位系统的「个人预约」。\n"
            f"查询 {first} 至 {last}，最多打开 {limit} 条已结束预约。\n"
            "仅在学校允许时点击确定。汇总结果将返回当前 MCP 客户端，不保存页面和登录信息。",
            parent=window, default="cancel",
        )
    finally:
        window.destroy()


def browser_stats(first, last, mode, limit=MAX_DETAILS):
    if mode not in {"campus", "webvpn"}:
        raise PageProblem("未配置浏览器模式")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=False)
        try:
            context = browser.new_context(accept_downloads=False)
            page = context.new_page()
            page.goto(PORTAL if mode == "webvpn" else HOME_URL, wait_until="domcontentloaded", timeout=30000)
            if not confirm(first, last, mode, limit):
                raise PageProblem("本人已取消读取")
            find_page = portal_page if mode == "webvpn" else personal_page
            target, reason = find_page(context)
            while target is None:
                if not context.pages or not retry_page(reason):
                    raise PageProblem(reason)
                target, reason = find_page(context)
            reader = SeatReader(target, mode)
            try:
                return reader.collect(first, last, limit)
            except Error:
                raise PageProblem(f"{reader.stage}失败，请检查登录或页面变化") from None
        finally:
            browser.close()
