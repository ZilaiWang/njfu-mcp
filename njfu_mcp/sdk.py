"""南京林业大学稳定 Python SDK（v1.0）：面向第三方 App、脚本与机器人直接调用。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional, Union

from .config import ConfigPaths, get_paths
from .service import CampusService


class NjfuClient:
    """南京林业大学校园数据稳定 Python SDK 客户端。

    所有便捷方法均经 ``CampusService`` 统一校验参数、脱敏输出、共享本机 0600 会话与熔断保护；
    亦可通过 ``client.call(tool_name, **kwargs)`` 直接调用全部 64 个 MCP 工具。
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

    def list_tools(self) -> list[dict[str, Any]]:
        """返回全部受支持工具的名称、描述与参数 Schema。"""
        return self.service.list_tools()

    def call(self, tool_name: str, /, **kwargs: Any) -> dict[str, Any]:
        """按工具名直接调用任意 njfu-mcp 能力，自动忽略值为 None 的可选参数。"""
        args = {k: v for k, v in kwargs.items() if v is not None}
        return self.service.call(tool_name, args)

    # ---- 认证与诊断 ----

    def status(self, *, probe: bool = False) -> dict[str, Any]:
        return self.call("njfu_status", probe=probe)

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

    def refresh_login(self, *, force: bool = False, service: str = "jwxt") -> dict[str, Any]:
        return self.call("njfu_refresh_login", force=force, service=service)

    # ---- 教务、成绩分析与可信证明 ----

    def calendar(self, *, semester: Optional[str] = None) -> dict[str, Any]:
        return self.call("njfu_jw_calendar", semester=semester)

    def schedule(
        self,
        *,
        weeks: Optional[list[int]] = None,
        semester: Optional[str] = None,
        fmt: str = "json",
    ) -> dict[str, Any]:
        return self.call("njfu_jw_schedule", weeks=weeks, semester=semester, format=fmt)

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
        course_attrs: Optional[list[str]] = None,
        course_natures: Optional[list[str]] = None,
        exclude_pe: bool = False,
        exclude_practice: bool = False,
        display_mode: str = "max",
        include_makeup: bool = False,
        include_courses: bool = False,
    ) -> dict[str, Any]:
        return self.call(
            "njfu_jw_gpa",
            semester=semester,
            courseAttrs=course_attrs,
            courseNatures=course_natures,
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
            saveDir=str(save_dir) if save_dir is not None else None,
            savePath=str(save_path) if save_path is not None else None,
            dryRun=dry_run,
        )

    def export_ics(
        self,
        *,
        kind: str = "courses",
        semester: Optional[str] = None,
        campus: str = "auto",
        closed_dates: Optional[list[str]] = None,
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
            closedDates=closed_dates,
            makeupDates=makeup_dates,
            alarmMinutes=alarm_minutes,
            saveDir=str(save_dir) if save_dir is not None else None,
            savePath=str(save_path) if save_path is not None else None,
        )

    # ---- 一卡通、电费与校园常用服务 ----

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

    def library_loans(self, *, kind: str = "current", page: int = 1, limit: int = 20) -> dict[str, Any]:
        return self.call("njfu_lib_loans", kind=kind, page=page, limit=limit)

    def chaoxing(self, *, scope: str = "courses", **kwargs: Any) -> dict[str, Any]:
        return self.call("njfu_chaoxing_query", scope=scope, **kwargs)
