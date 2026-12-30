"""南京林业大学稳定 Python SDK：面向第三方 App、脚本与机器人直接调用。"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Optional, Sequence, Union

from .auth import UiaAuthManager
from .config import ConfigPaths, get_paths
from .errors import InvalidArgumentError
from .service import CampusService, TOOL_BY_NAME


def _normalize_sdk_arg(val: Any) -> Any:
    """将 Python 常见的 Path / tuple 自动规范为 JSON Schema 兼容类型。"""
    if isinstance(val, os.PathLike):
        return os.fspath(val)
    if isinstance(val, tuple):
        return [_normalize_sdk_arg(x) for x in val]
    if isinstance(val, list):
        return [_normalize_sdk_arg(x) for x in val]
    if isinstance(val, dict):
        return {k: _normalize_sdk_arg(v) for k, v in val.items()}
    return val


class NjfuClient:
    """南京林业大学校园数据稳定 Python SDK 客户端。

    所有便捷方法均经 ``CampusService`` 统一校验参数、脱敏输出、共享本机 0600 会话与熔断保护；
    亦可通过 ``client.call(tool_name, **kwargs)`` 直接调用全部 64 个 MCP 工具，
    或经 ``client.auth`` / ``client.service`` 复用底层统一认证与适配器编写自定义扩展。
    """

    def __init__(
        self,
        *,
        config_dir: Optional[Union[str, Path]] = None,
        service: Optional[CampusService] = None,
    ) -> None:
        if service is not None:
            self.service = service
        else:
            paths: Optional[ConfigPaths] = get_paths(Path(config_dir)) if config_dir is not None else None
            self.service = CampusService(paths=paths)

    @property
    def auth(self) -> UiaAuthManager:
        """底层统一身份认证管理器（可供自定义校园适配器直接复用）。"""
        return self.service.auth

    @property
    def paths(self) -> ConfigPaths:
        """当前客户端使用的本机配置与会话目录路径。"""
        return self.service.paths

    def __repr__(self) -> str:
        return f"NjfuClient(config_dir={str(self.paths.root)!r})"

    def list_tools(self) -> list[dict[str, Any]]:
        """返回全部受支持工具的名称、描述与参数 Schema。"""
        return self.service.list_tools()

    def tool_names(self) -> list[str]:
        """返回全部 64 个工具名称列表，便于脚本动态发现与自省。"""
        return [t["name"] for t in self.service.list_tools()]

    def tool_schema(self, tool_name: str) -> dict[str, Any]:
        """按名称查询单个工具的完整元信息与入参 Schema。"""
        tool = TOOL_BY_NAME.get(tool_name)
        if not tool:
            raise InvalidArgumentError(f"未知工具：{tool_name}")
        return tool

    def call(self, tool_name: str, /, **kwargs: Any) -> dict[str, Any]:
        """按工具名直接调用任意 njfu-mcp 能力，自动忽略 None 并兼容 Path / tuple 传参。"""
        args = {k: _normalize_sdk_arg(v) for k, v in kwargs.items() if v is not None}
        return self.service.call(tool_name, args)

    # ---- 认证与诊断 ----

    def status(self, *, probe: bool = False) -> dict[str, Any]:
        return self.call("njfu_status", probe=probe)

    def probe(self) -> dict[str, Any]:
        """无登录态检测公开校内入口连通性。"""
        return self.service.probe_systems()

    def login_begin(
        self,
        *,
        student_no: Optional[str] = None,
        password: Optional[str] = None,
        service: str = "jwxt",
        send_sms: bool = True,
    ) -> dict[str, Any]:
        return self.call("njfu_login_begin", studentNo=student_no, password=password, service=service, sendSms=send_sms)

    def login_verify(self, code: str, *, trust_device: bool = True) -> dict[str, Any]:
        return self.call("njfu_login_verify", code=code, trustDevice=trust_device)

    def interactive_login(self, *, service: str = "jwxt") -> dict[str, Any]:
        """终端交互式一步登录（自动发短信并绑定可信设备）。"""
        return self.service.interactive_login(service=self.service._resolve_service_url(service))

    def refresh_login(self, *, force: bool = False, service: str = "jwxt") -> dict[str, Any]:
        return self.call("njfu_refresh_login", force=force, service=service)

    def clear_session(self, *, keep_trusted_device: bool = False) -> dict[str, Any]:
        """清理本机 Cookie 会话与全部子系统内存令牌（切号或登出前调用）。"""
        return self.service.clear_session(keep_trusted_device=keep_trusted_device)

    # ---- 教务、成绩分析、日历导出、证明与评教 ----

    def calendar(self, *, semester: Optional[str] = None) -> dict[str, Any]:
        return self.call("njfu_jw_calendar", semester=semester)

    def schedule(
        self,
        *,
        weeks: Optional[Sequence[int]] = None,
        semester: Optional[str] = None,
        fmt: str = "json",
    ) -> dict[str, Any]:
        return self.call("njfu_jw_schedule", weeks=list(weeks) if weeks is not None else None, semester=semester, format=fmt)

    def classrooms(
        self,
        *,
        week: int,
        semester: Optional[str] = None,
        campus: Optional[str] = None,
        match: Optional[str] = None,
        weekday: Optional[int] = None,
        slot: Optional[str] = None,
    ) -> dict[str, Any]:
        return self.call(
            "njfu_jw_classrooms",
            week=week,
            semester=semester,
            campus=campus,
            match=match,
            weekday=weekday,
            slot=slot,
        )

    def grades(
        self,
        *,
        kind: str = "course",
        semester: Optional[str] = None,
        course: Optional[str] = None,
        display_mode: str = "all",
        only_failed: bool = False,
        include_makeup: bool = False,
    ) -> dict[str, Any]:
        return self.call(
            "njfu_jw_grades",
            kind=kind,
            semester=semester,
            course=course,
            displayMode=display_mode,
            onlyFailed=only_failed,
            includeMakeup=include_makeup,
        )

    def gpa(
        self,
        *,
        semester: Optional[str] = None,
        course_attrs: Optional[Sequence[str]] = None,
        course_natures: Optional[Sequence[str]] = None,
        exclude_pe: bool = False,
        exclude_practice: bool = False,
        display_mode: str = "max",
        include_makeup: bool = False,
        include_courses: bool = False,
    ) -> dict[str, Any]:
        return self.call(
            "njfu_jw_gpa",
            semester=semester,
            courseAttrs=list(course_attrs) if course_attrs is not None else None,
            courseNatures=list(course_natures) if course_natures is not None else None,
            excludePE=exclude_pe,
            excludePractice=exclude_practice,
            displayMode=display_mode,
            includeMakeup=include_makeup,
            includeCourses=include_courses,
        )

    def exams(
        self,
        *,
        kind: str = "schedule",
        semester: Optional[str] = None,
        exam_name: Optional[str] = None,
        term_type: Optional[str] = None,
    ) -> dict[str, Any]:
        return self.call("njfu_jw_exams", kind=kind, semester=semester, examName=exam_name, termType=term_type)

    def profile(self) -> dict[str, Any]:
        return self.call("njfu_jw_profile")

    def plan(self, *, kind: str = "execution", **kwargs: Any) -> dict[str, Any]:
        return self.call("njfu_jw_plan", kind=kind, **kwargs)

    def certificates(self, *, mode: str = "history") -> dict[str, Any]:
        return self.call("njfu_jw_certificates", mode=mode)

    def certificate_generate(
        self,
        *,
        manage_id: Optional[str] = None,
        cert_type: Optional[str] = None,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        return self.call(
            "njfu_jw_certificate_action",
            action="generate",
            manageId=manage_id,
            certType=cert_type,
            dryRun=dry_run,
        )

    def certificate_download(
        self,
        *,
        generation_id: Optional[str] = None,
        manage_id: Optional[str] = None,
        cert_type: Optional[str] = None,
        save_dir: Optional[Union[str, Path]] = None,
        save_path: Optional[Union[str, Path]] = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        return self.call(
            "njfu_jw_certificate_action",
            action="download",
            generationId=generation_id,
            manageId=manage_id,
            certType=cert_type,
            saveDir=save_dir,
            savePath=save_path,
            dryRun=dry_run,
        )

    def export_ics(
        self,
        *,
        kind: str = "courses",
        semester: Optional[str] = None,
        campus: str = "auto",
        closed_dates: Optional[Sequence[str]] = None,
        makeup_dates: Optional[dict[str, str]] = None,
        alarm_minutes: int = 15,
        save_dir: Optional[Union[str, Path]] = None,
        save_path: Optional[Union[str, Path]] = None,
    ) -> dict[str, Any]:
        """将课表（含备注小字整周课设/实习）和/或考试按南林全校区作息导出为本地 .ics 日历文件。"""
        return self.call(
            "njfu_jw_export_ics",
            kind=kind,
            semester=semester,
            campus=campus,
            closedDates=list(closed_dates) if closed_dates is not None else None,
            makeupDates=makeup_dates,
            alarmMinutes=alarm_minutes,
            saveDir=save_dir,
            savePath=save_path,
        )

    def pingjia_list(
        self,
        *,
        scope: str = "courses",
        task_id: Optional[str] = None,
        semester: Optional[str] = None,
        course_eval_id: Optional[str] = None,
        only_pending: bool = False,
    ) -> dict[str, Any]:
        return self.call(
            "njfu_pingjia_list",
            scope=scope,
            taskId=task_id,
            semester=semester,
            courseEvalId=course_eval_id,
            onlyPending=only_pending,
        )

    def pingjia_submit(
        self,
        *,
        action: str = "submit_all",
        task_id: Optional[str] = None,
        semester: Optional[str] = None,
        scores: Optional[dict[str, Any]] = None,
        course_eval_id: Optional[str] = None,
        course_name: Optional[str] = None,
        preset: str = "excellent",
        target_score: Optional[float] = None,
        comment: Optional[str] = None,
        item_choices: Optional[dict[str, str]] = None,
        avoid_identical: bool = True,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        return self.call(
            "njfu_pingjia_submit",
            action=action,
            taskId=task_id,
            semester=semester,
            scores=scores,
            courseEvalId=course_eval_id,
            courseName=course_name,
            preset=preset,
            targetScore=target_score,
            comment=comment,
            itemChoices=item_choices,
            avoidIdentical=avoid_identical,
            dryRun=dry_run,
        )

    # ---- 一卡通、电费、财务与后勤 ----

    def card(self, *, include_summary: bool = False) -> dict[str, Any]:
        return self.call("njfu_ehall_card", includeSummary=include_summary)

    def icard_summary(self, *, date_from: Optional[str] = None, date_to: Optional[str] = None) -> dict[str, Any]:
        return self.call("njfu_icard_summary", dateFrom=date_from, dateTo=date_to)

    def icard_bills(
        self,
        *,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        bill_type: str = "all",
        page: int = 1,
        limit: int = 20,
    ) -> dict[str, Any]:
        return self.call(
            "njfu_icard_bills",
            dateFrom=date_from,
            dateTo=date_to,
            type=bill_type,
            page=page,
            limit=limit,
        )

    def electricity(
        self,
        *,
        campus: Optional[str] = None,
        group: Optional[str] = None,
        feeitem_id: Optional[str] = None,
        building: Optional[str] = None,
        room: Optional[str] = None,
        meter: str = "all",
    ) -> dict[str, Any]:
        return self.call(
            "njfu_icard_electricity",
            campus=campus,
            group=group,
            feeitemId=feeitem_id,
            building=building,
            room=room,
            meter=meter,
        )

    def icard_charges(
        self,
        *,
        page: int = 1,
        limit: int = 20,
        include_items: bool = False,
        shower_phone: Optional[str] = None,
    ) -> dict[str, Any]:
        return self.call(
            "njfu_icard_charges",
            page=page,
            limit=limit,
            includeItems=include_items,
            showerPhone=shower_phone,
        )

    def pay(self, *, scope: str = "all", bill_no: Optional[str] = None) -> dict[str, Any]:
        return self.call("njfu_pay_query", scope=scope, billNo=bill_no)

    def bus_schedules(
        self,
        *,
        mode: str = "regular",
        date: Optional[str] = None,
        direction: Optional[str] = None,
    ) -> dict[str, Any]:
        return self.call("njfu_bus_schedules", mode=mode, date=date, direction=direction)

    # ---- 学工请假、第二课堂、学习与凭证 ----

    def leaves(
        self,
        *,
        status: str = "all",
        page: int = 1,
        page_size: int = 20,
        include_notifications: bool = True,
    ) -> dict[str, Any]:
        return self.call(
            "njfu_zhxg_leave_list",
            status=status,
            page=page,
            pageSize=page_size,
            includeNotifications=include_notifications,
        )

    def leave_apply(
        self,
        *,
        start_time: str,
        end_time: str,
        reason: str,
        destination: str,
        category: str = "事假",
        phone: Optional[str] = None,
        parent_notified: bool = True,
        leave_type_code: Optional[str] = None,
        extend_leave_id: Optional[str] = None,
        save_draft: bool = False,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        return self.call(
            "njfu_zhxg_leave_apply",
            startTime=start_time,
            endTime=end_time,
            reason=reason,
            destination=destination,
            category=category,
            phone=phone,
            parentNotified=parent_notified,
            leaveTypeCode=leave_type_code,
            extendLeaveId=extend_leave_id,
            saveDraft=save_draft,
            dryRun=dry_run,
        )

    def leave_action(
        self,
        *,
        action: str,
        leave_id: str,
        report_back_id: Optional[str] = None,
        return_time: Optional[str] = None,
        save_draft: bool = False,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        return self.call(
            "njfu_zhxg_leave_action",
            action=action,
            leaveId=leave_id,
            reportBackId=report_back_id,
            returnTime=return_time,
            saveDraft=save_draft,
            dryRun=dry_run,
        )

    def sjyr_profile(self, *, include_rules: bool = False) -> dict[str, Any]:
        return self.call("njfu_sjyr_profile", includeRules=include_rules)

    def chaoxing(self, *, scope: str = "courses", **kwargs: Any) -> dict[str, Any]:
        return self.call("njfu_chaoxing_query", scope=scope, **kwargs)

    def zzdy(self, *, scope: str = "all", page: int = 1, limit: int = 20) -> dict[str, Any]:
        return self.call("njfu_zzdy_query", scope=scope, page=page, limit=limit)

    def sjjx(self, *, scope: str = "overview", section: str = "notices", limit: int = 20) -> dict[str, Any]:
        return self.call("njfu_sjjx_query", scope=scope, section=section, limit=limit)

    # ---- 图书馆、文体演出与融合门户 ----

    def library_loans(self, *, kind: str = "current", page: int = 1, limit: int = 20) -> dict[str, Any]:
        return self.call("njfu_lib_loans", kind=kind, page=page, limit=limit)

    def library_search(
        self,
        *,
        query: Optional[str] = None,
        mode: str = "search",
        field: str = "all",
        only_on_shelf: bool = False,
        sort_by: Optional[str] = None,
        page: int = 1,
        limit: int = 10,
    ) -> dict[str, Any]:
        return self.call(
            "njfu_lib_search",
            mode=mode,
            query=query,
            field=field,
            onlyOnShelf=only_on_shelf,
            sortBy=sort_by,
            page=page,
            limit=limit,
        )

    def seat_rooms(
        self,
        *,
        floor: Optional[int] = None,
        room_name: Optional[str] = None,
        date: Optional[str] = None,
        seat_name: Optional[str] = None,
        preference: Optional[str] = None,
        start_time: Optional[str] = None,
        end_time: Optional[str] = None,
        only_available: bool = False,
        limit: int = 40,
    ) -> dict[str, Any]:
        return self.call(
            "njfu_seat_rooms",
            floor=floor,
            roomName=room_name,
            date=date,
            seatName=seat_name,
            preference=preference,
            startTime=start_time,
            endTime=end_time,
            onlyAvailable=only_available,
            limit=limit,
        )

    def seat_status(
        self,
        *,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        include_stats: bool = True,
        deduct_temp_leave: bool = False,
        page: int = 1,
        limit: int = 50,
    ) -> dict[str, Any]:
        return self.call(
            "njfu_seat_status",
            dateFrom=date_from,
            dateTo=date_to,
            includeStats=include_stats,
            deductTempLeave=deduct_temp_leave,
            page=page,
            limit=limit,
        )

    def lib_spaces(
        self,
        *,
        kind: str = "study_room",
        date: Optional[str] = None,
        keyword: Optional[str] = None,
        start_time: Optional[str] = None,
        end_time: Optional[str] = None,
        only_available: bool = False,
    ) -> dict[str, Any]:
        return self.call(
            "njfu_lib_spaces",
            kind=kind,
            date=date,
            keyword=keyword,
            startTime=start_time,
            endTime=end_time,
            onlyAvailable=only_available,
        )

    def xz_badminton_grid(
        self,
        *,
        campus: str = "xinzhuang",
        date: Optional[str] = None,
        venue: str = "all",
        only_available: bool = False,
    ) -> dict[str, Any]:
        return self.call(
            "njfu_xz_badminton_grid",
            campus=campus,
            date=date,
            venue=venue,
            onlyAvailable=only_available,
        )

    def badminton_grid(
        self,
        *,
        date: Optional[str] = None,
        court_id: Optional[int] = None,
        only_available: bool = False,
        student_only: bool = True,
    ) -> dict[str, Any]:
        return self.call(
            "njfu_badminton_grid",
            date=date,
            courtId=court_id,
            onlyAvailable=only_available,
            studentOnly=student_only,
        )

    def art_events(
        self,
        *,
        event_id: Optional[int] = None,
        page: int = 1,
        limit: int = 20,
        only_bookable: bool = False,
    ) -> dict[str, Any]:
        return self.call(
            "njfu_art_events",
            eventId=event_id,
            page=page,
            limit=limit,
            onlyBookable=only_bookable,
        )

    def notices(
        self,
        *,
        scope: str = "dept",
        site: Optional[str] = None,
        column: Optional[str] = None,
        limit: int = 10,
    ) -> dict[str, Any]:
        return self.call("njfu_ehall_notices", scope=scope, site=site, column=column, limit=limit)

    def email(self, *, limit: int = 20) -> dict[str, Any]:
        return self.call("njfu_ehall_email", limit=limit)

    def tasks(
        self,
        *,
        scope: str = "all",
        page: int = 1,
        limit: int = 20,
        include_apaas: bool = True,
    ) -> dict[str, Any]:
        return self.call("njfu_ehall_tasks", scope=scope, page=page, limit=limit, includeApaas=include_apaas)

    def ehall_schedule(
        self,
        *,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        include_categories: bool = False,
        include_ics: bool = False,
    ) -> dict[str, Any]:
        return self.call(
            "njfu_ehall_schedule",
            startDate=start_date,
            endDate=end_date,
            includeCategories=include_categories,
            includeIcs=include_ics,
        )

    def teacher_search(
        self,
        *,
        name: Optional[str] = None,
        department: Optional[str] = None,
        discipline: Optional[str] = None,
        title: Optional[str] = None,
        profile_url: Optional[str] = None,
        page: int = 1,
        limit: int = 16,
    ) -> dict[str, Any]:
        return self.call(
            "njfu_teacher_search",
            name=name,
            department=department,
            discipline=discipline,
            title=title,
            profileUrl=profile_url,
            page=page,
            limit=limit,
        )
