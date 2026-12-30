"""统一业务门面（CampusService）：集中管理工具元数据、入参校验与子系统分发。"""

from __future__ import annotations

import math
import platform
import re
from typing import Any, Callable, Optional

from . import SERVER_NAME, __version__
from .adapters.art import ArtAdapter
from .adapters.badminton import BadmintonAdapter
from .adapters.base import utc_local_now_iso
from .adapters.bus import BusAdapter, DIRECTIONS as BUS_DIRECTIONS
from .adapters.chaoxing import ChaoxingAdapter
from .adapters.ehall import EhallAdapter
from .adapters.icard import IcardAdapter
from .adapters.jwxt import CLASSROOM_SLOTS, JwxtAdapter, validate_safe_jwxt_path
from .adapters.library import LibraryAdapter
from .adapters.libseat import LibseatAdapter
from .adapters.pay import PayAdapter
from .adapters.pingjia import PingjiaAdapter
from .adapters.repair import RepairAdapter
from .adapters.sjjx import SjjxAdapter
from .adapters.sjyr import SjyrAdapter
from .adapters.sports import SportsAdapter
from .adapters.teacher import TeacherAdapter
from .adapters.zhxg import ZhxgAdapter
from .adapters.zzdy import ZzdyAdapter
from .auth import EHALL_SERVICE, JWXT_SERVICE, UiaAuthManager, ZHXG_SERVICE
from .config import ConfigPaths, get_paths, inspect_local_status
from .errors import InvalidArgumentError
from .ics import export_campus_ics

SEMESTER_RE = r"^\d{4}-\d{4}-[123]$"
DATE_RE = r"^\d{4}-\d{2}-\d{2}$"
TIME_RE = r"^\d{2}:\d{2}$"
DATETIME_RE = r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$"
CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")

READ_ONLY_ANNOTATIONS = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": True,
}
AUTH_ACT_ANNOTATIONS = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": True,
}
WRITE_ACT_ANNOTATIONS = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": False,
    "openWorldHint": True,
}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "njfu_status",
        "title": "环境与会话自检",
        "description": "离线检查本机凭据/会话权限与熔断状态（不读密码或 Cookie）；probe=true 时测公网入口连通性。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "probe": {"type": "boolean", "description": "是否探测公开入口连通性，默认 false。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "环境与会话自检", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_login_begin",
        "title": "登录 / 触发双因子短信",
        "description": "登录统一身份认证（可选传 studentNo+password 存本机 0600）。新设备触发双因子时自动发短信并返回 status=sms_sent。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "studentNo": {"type": "string", "maxLength": 40, "description": "可选：学号/工号（须与 password 同传）。"},
                "password": {"type": "string", "maxLength": 128, "description": "可选：密码（仅存本机 0600，不回显）。"},
                "service": {"type": "string", "enum": ["jwxt", "ehall", "zhxg"], "description": "目标子系统，默认 jwxt。"},
                "sendSms": {"type": "boolean", "description": "触发双因子时是否立即发短信，默认 true。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "登录 / 触发双因子短信", **AUTH_ACT_ANNOTATIONS},
    },
    {
        "name": "njfu_login_verify",
        "title": "提交双因子验证码",
        "description": "提交短信验证码完成登录，默认自动设为可信设备并持久保存会话。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "code": {"type": "string", "maxLength": 16, "description": "收到的短信验证码。"},
                "trustDevice": {"type": "boolean", "description": "是否设为可信设备，默认 true。"},
            },
            "required": ["code"],
            "additionalProperties": False,
        },
        "annotations": {"title": "提交双因子验证码", **AUTH_ACT_ANNOTATIONS},
    },
    {
        "name": "njfu_refresh_login",
        "title": "续期统一认证会话",
        "description": "复用现有 TGC 换票续期；force=true 时强制重登并尝试解除熔断。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "force": {"type": "boolean", "description": "是否强制重登，默认 false。"},
                "service": {"type": "string", "enum": ["jwxt", "ehall", "zhxg"], "description": "目标子系统，默认 jwxt。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "续期统一认证会话", **AUTH_ACT_ANNOTATIONS},
    },
    {
        "name": "njfu_jw_calendar",
        "title": "教学周历查看",
        "description": "只读查询教学周历：返回开学日期、全部教学周起止日期及今天对应的教学周次。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "semester": {"type": "string", "pattern": SEMESTER_RE, "description": "学年学期，省略查当前学期。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "教学周历查看", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_jw_schedule",
        "title": "个人学期课表（含未排课与集中实践）",
        "description": "只读查询个人学期理论课表（含精确节次与单双周），同时返回未排课/集中实践课程（如课程设计、军事技能、线上公选课）、课表备注与完整课程名册。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "weeks": {
                    "type": "array",
                    "items": {"type": "integer", "minimum": 1, "maximum": 30},
                    "maxItems": 30,
                    "description": "按周次筛选（1-30），省略返回全学期。",
                },
                "semester": {"type": "string", "pattern": SEMESTER_RE, "description": "学年学期，如 2026-2027-1。"},
                "format": {"type": "string", "enum": ["text", "json"], "description": "返回格式，默认 text。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "个人学期课表", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_jw_lookup_schedule",
        "title": "班级 / 教师 / 课程课表查询",
        "description": "只读查询全校班级课表、教师课表或课程课表。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["class", "teacher", "course"], "description": "class=班级 / teacher=教师 / course=课程。"},
                "query": {"type": "string", "maxLength": 60, "description": "班级号、教师姓名或课程名称关键词。"},
                "semester": {"type": "string", "pattern": SEMESTER_RE, "description": "学年学期，省略按当前学期。"},
                "week": {"type": "integer", "minimum": 1, "maximum": 30, "description": "可选：按单周筛选（1-30）。"},
            },
            "required": ["kind", "query"],
            "additionalProperties": False,
        },
        "annotations": {"title": "班级 / 教师 / 课程课表查询", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_jw_classrooms",
        "title": "教室课表 / 空闲教室",
        "description": "只读查询教室占用；同时传 weekday 和 slot 时额外返回空闲教室列表。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "week": {"type": "integer", "minimum": 1, "maximum": 30, "description": "周次（1-30），必填。"},
                "semester": {"type": "string", "pattern": SEMESTER_RE, "description": "学年学期，省略按当前学期。"},
                "campus": {"type": "string", "maxLength": 40, "description": "校区：本部(默认)/汤山/淮安/白马。"},
                "match": {"type": "string", "maxLength": 50, "description": "教室名关键词（如 502、9A）。"},
                "weekday": {"type": "integer", "minimum": 1, "maximum": 7, "description": "星期（1-7），须与 slot 同传。"},
                "slot": {"type": "string", "enum": CLASSROOM_SLOTS, "description": "大节：0102/0304/0506/0708/091011，须与 weekday 同传。"},
            },
            "required": ["week"],
            "additionalProperties": False,
        },
        "annotations": {"title": "教室课表 / 空闲教室", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_jw_grades",
        "title": "成绩与加分查询",
        "description": "只读查询成绩：course=课程成绩(默认，附带本地南林 4.5 制 GPA 与加权均分摘要) / level=等级考试(CET等) / recognition=成绩认定 / policy=形势与政策 / bonus=发展因素加分。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {
                    "type": "string",
                    "enum": ["course", "level", "recognition", "policy", "bonus"],
                    "description": "查询类别，默认 course。",
                },
                "semester": {"type": "string", "pattern": SEMESTER_RE, "description": "开课学期，省略查全部。"},
                "course": {"type": "string", "maxLength": 100, "description": "课程名关键词。"},
                "displayMode": {
                    "type": "string",
                    "enum": ["all", "max"],
                    "description": "all=全部/原始成绩(默认)，max=最好成绩（仅 course）。",
                },
                "onlyFailed": {"type": "boolean", "description": "只看未及格课程，默认 false（仅 course）。"},
                "includeMakeup": {"type": "boolean", "description": "是否包含补重成绩，默认 false（仅 course）。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "成绩与加分查询", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_jw_gpa",
        "title": "成绩分析与绩点计算（南林 4.5 制 / 加权均分）",
        "description": "纯本地计算（0 额外教务请求）：自动输出南林官方 4.5 制绩点、加权平均分、按学期趋势、按课程属性与课程性质分组统计及分数段分布，支持按学期/课程属性/课程性质/排除体育或实践课灵活筛选。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "semester": {"type": "string", "pattern": SEMESTER_RE, "description": "可选：只统计指定学期。"},
                "courseAttrs": {
                    "type": "array",
                    "items": {"type": "string", "maxLength": 20},
                    "maxItems": 10,
                    "description": "可选：按课程属性筛选，如 [\"必修\"] 或 [\"必修\", \"选修\"]。",
                },
                "courseNatures": {
                    "type": "array",
                    "items": {"type": "string", "maxLength": 30},
                    "maxItems": 10,
                    "description": "可选：按课程性质关键词筛选，如 [\"专业基础课\", \"专业特色课\"]。",
                },
                "excludePE": {"type": "boolean", "description": "是否排除体育与体质健康课，默认 false。"},
                "excludePractice": {"type": "boolean", "description": "是否排除集中实践课，默认 false。"},
                "displayMode": {"type": "string", "enum": ["max", "all"], "description": "max=按最高成绩(默认) / all=全部原始成绩。"},
                "includeMakeup": {"type": "boolean", "description": "是否包含补重成绩，默认 false。"},
                "includeCourses": {"type": "boolean", "description": "是否附带逐门课换算明细，默认 false。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "成绩分析与绩点计算", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_jw_exams",
        "title": "考试安排与考试事务查询（补考 / 缓考 / 免听 / 重修）",
        "description": "只读查询考试安排与考试事务原始数据：schedule=考试安排(默认，自动汇总学期全部考试批次与考场座位号) / makeup=补考报名 / defer=缓考申请 / exempt=免听申请 / retake=重修报名选课 / affairs=一键汇总补考·缓考·免听·重修全部 4 项状态。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {
                    "type": "string",
                    "enum": ["schedule", "makeup", "defer", "exempt", "retake", "affairs"],
                    "description": "查询类别，默认 schedule。",
                },
                "semester": {"type": "string", "pattern": SEMESTER_RE, "description": "学年学期，省略按当前学期。"},
                "examName": {"type": "string", "maxLength": 80, "description": "可选：考试批次关键词如 期末、新庄、补考（仅 schedule）。"},
                "termType": {"type": "string", "enum": ["期初", "期中", "期末", "1", "2", "3"], "description": "可选：学期类别（仅 schedule）。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "考试安排与考试事务查询（补考 / 缓考 / 免听 / 重修）", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_jw_profile",
        "title": "学籍卡片",
        "description": "只读查询学籍卡片信息（身份证、手机号、邮箱、住址等自动脱敏）。",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"title": "学籍卡片", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_jw_plan",
        "title": "培养方案 / 执行计划 / 学习完成情况审核报告 / 学业预警",
        "description": "只读查询培养管理与学习完成情况原始数据：execution=执行计划(默认) / completion=培养方案及完成情况 / progress=教学进程 / audit_attr=学习完成情况(按课程属性：必修·选修·公选已修与正修读学分) / audit_nature=学习完成情况(按课程性质) / audit_system=学习完成情况(按课程体系：要求·已修·正修读·还需学分) / audit_compare=跨专业修读完成情况对比 / academic_warning=学业预警通知与预警课程查询。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {
                    "type": "string",
                    "enum": ["execution", "completion", "progress", "audit_attr", "audit_nature", "audit_system", "audit_compare", "academic_warning"],
                    "description": "查询类别，默认 execution。",
                },
                "semester": {"type": "string", "pattern": SEMESTER_RE, "description": "单学期过滤（仅 execution）。"},
                "years": {"type": "integer", "minimum": 1, "maximum": 8, "description": "学年数，默认 4（仅 execution）。"},
                "startYear": {"type": "integer", "minimum": 2000, "maximum": 2100, "description": "起始学年（仅 execution）。"},
                "detail": {"type": "boolean", "description": "是否返回学时/考核方式/开课单位（仅 execution）。"},
                "grade": {"type": "string", "pattern": r"^\d{4}$", "description": "对比目标年级如 2024（仅 audit_system / audit_compare）。"},
                "college": {"type": "string", "maxLength": 60, "description": "对比目标院系名称关键词或代码如 信息 / 08（仅 audit_system / audit_compare）。"},
                "major": {"type": "string", "maxLength": 60, "description": "对比目标专业名称关键词如 人工智能（仅 audit_system / audit_compare）。"},
                "majorId": {"type": "string", "maxLength": 64, "description": "可选：目标专业 jx01ndid（仅 audit_system / audit_compare）。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "培养方案 / 执行计划 / 学习完成情况审核报告", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_jw_selection",
        "title": "预选与选课结果查询",
        "description": "严格只读查询选课管理数据：result=选课结果查询(默认) / preselect=学生预选查询。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["result", "preselect"], "description": "result=选课结果 / preselect=预选查询。"},
                "semester": {"type": "string", "pattern": SEMESTER_RE, "description": "学年学期，省略按当前学期。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "预选与选课结果查询", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_jw_certificates",
        "title": "教务可信证明记录查询",
        "description": "只读查询教务可信证明：history=历史生成记录与 generationId/下载路径(默认) / types=支持生成并签章的 6 类证明列表（中英文成绩单、微专业成绩单、等级考试证明、在读证明）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["history", "types"], "description": "history=历史记录 / types=可生成类型。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "教务可信证明记录查询", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_jw_certificate_action",
        "title": "教务可信证明生成签章与 PDF 下载",
        "description": "教务可信证明操作：generate=向教务申请一键生成并加盖电子签章（默认 dryRun=true 先核对不签发，用户确认后传 dryRun=false 执行）；download=直接下载已签发的带电子签章 PDF 到本机（默认保存至 ~/Downloads）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["generate", "download"], "description": "操作类型：generate=生成并签章 / download=下载 PDF。"},
                "manageId": {"type": "string", "maxLength": 16, "description": "证明类型编号（如 01=中文成绩单、02=英文成绩单、06=在读证明）。"},
                "certType": {"type": "string", "maxLength": 60, "description": "证明类型名称关键词（如 中文成绩单 / 英文成绩单 / 在读证明，与 manageId 二选一）。"},
                "generationId": {"type": "string", "maxLength": 64, "description": "可选：下载指定历史记录的 generationId（仅 download，省略默认下载最新匹配项）。"},
                "saveDir": {"type": "string", "maxLength": 400, "description": "可选：PDF 保存目录（仅 download，默认 ~/Downloads）。"},
                "savePath": {"type": "string", "maxLength": 400, "description": "可选：PDF 完整保存路径（仅 download，优先于 saveDir）。"},
                "dryRun": {"type": "boolean", "description": "generate 默认 true（先核对不签发）；download 默认 false（直接下载，传 true 可仅预览路径）。"},
            },
            "required": ["action"],
            "additionalProperties": False,
        },
        "annotations": {"title": "教务可信证明生成签章与 PDF 下载", **WRITE_ACT_ANNOTATIONS},
    },
    {
        "name": "njfu_jw_export_ics",
        "title": "课表与考试导出为标准日历（.ics）",
        "description": "按南林全校区（自动识别或指定新庄/白马/淮安/汤山）真实作息，将课表（含备注小字整周课设/实习全天日程）和/或考试安排（含考场座位）导出为标准 .ics 日历文件到本地（默认 ~/Downloads），支持节假日停课与调休补课映射。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["courses", "exams", "all"], "description": "导出内容：courses=课表(默认) / exams=考试 / all=合并课表与考试。"},
                "semester": {"type": "string", "pattern": SEMESTER_RE, "description": "可选：学年学期，省略导出当前学期。"},
                "campus": {"type": "string", "enum": ["auto", "xinzhuang", "baima", "huaian", "tangshan"], "description": "校区作息：auto=按教室自动识别(默认) / xinzhuang / baima(上午 08:30) / huaian / tangshan。"},
                "closedDates": {
                    "type": "array",
                    "items": {"type": "string", "pattern": DATE_RE},
                    "maxItems": 60,
                    "description": "可选：停课/放假日期列表（YYYY-MM-DD），仅影响课表不影响考试。",
                },
                "makeupDates": {
                    "type": "object",
                    "description": "可选：调休补课映射 {\"补课日YYYY-MM-DD\": \"原授课日YYYY-MM-DD\"}。",
                },
                "alarmMinutes": {"type": "integer", "minimum": 0, "maximum": 1440, "description": "可选：提前提醒分钟数，默认 15（0 表示不设提醒）。"},
                "saveDir": {"type": "string", "maxLength": 400, "description": "可选：保存目录，默认 ~/Downloads。"},
                "savePath": {"type": "string", "maxLength": 400, "description": "可选：完整保存文件路径（优先于 saveDir）。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "课表与考试导出为标准日历（.ics）", **WRITE_ACT_ANNOTATIONS},
    },
    {
        "name": "njfu_jw_modules",
        "title": "教务功能菜单",
        "description": "只读列出教务系统当前账号可用的全部功能菜单及路径。",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"title": "教务功能菜单", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_jw_page",
        "title": "教务只读页面探测",
        "description": "受限只读 GET 抓取教务 /jsxsd/ 站内查询页，自动拒绝写路径与外站链接。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "maxLength": 500, "description": "以 /jsxsd/ 开头的站内只读路径。"},
            },
            "required": ["path"],
            "additionalProperties": False,
        },
        "annotations": {"title": "教务只读页面探测", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_ehall_card",
        "title": "一卡通余额查询",
        "description": "只读查询校园一卡通当前余额（元）；includeSummary=true 时顺带返回图书已借册数与当前教学周。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "includeSummary": {"type": "boolean", "description": "是否附带图书借阅册数与当前周次，默认 false。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "一卡通余额查询", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_ehall_notices",
        "title": "融合门户通知公告",
        "description": "只读查询通知公告与校园资讯：dept=本人所属学院通知公告(默认) / school=南林要闻 / columns=列出全校可查站点栏目；也支持按 site/column 指定任意单位。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "scope": {"type": "string", "enum": ["dept", "school", "columns"], "description": "查询范围，默认 dept。"},
                "site": {"type": "string", "maxLength": 60, "description": "可选：单位或站点关键词（如 学生工作部、教务处）。"},
                "column": {"type": "string", "maxLength": 60, "description": "可选：栏目关键词（如 通知公告、校园快讯、学术交流）。"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "description": "返回条数，默认 10。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "融合门户通知公告", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_zhxg_leave_list",
        "title": "请假与销假记录查询",
        "description": "只读查询智慧学工「我的请假」与关联销假记录（脱敏手机号），默认附带未读数及近期流程通知。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {
                    "type": "string",
                    "enum": ["all", "pending", "approved", "rejected", "draft", "unreported"],
                    "description": "状态过滤：all(默认)/pending(审核中)/approved(已通过)/rejected(退回)/draft(草稿)/unreported(待销假)。",
                },
                "page": {"type": "integer", "minimum": 1, "maximum": 100, "description": "页码，默认 1。"},
                "pageSize": {"type": "integer", "minimum": 1, "maximum": 100, "description": "每页条数，默认 20。"},
                "includeNotifications": {"type": "boolean", "description": "是否附带请假流程通知，默认 true。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "请假与销假记录查询", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_zhxg_leave_detail",
        "title": "请假详情与审批流程",
        "description": "只读查询单条请假完整详情、服务端审批节点日志（提交/辅导员审核/意见）、关联销假状态及对应全流程通知。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "leaveId": {"type": "string", "maxLength": 64, "description": "请假单 ID（来自 njfu_zhxg_leave_list）。"},
                "includeReportBack": {"type": "boolean", "description": "是否附带关联销假单详情，默认 true。"},
                "includeNotifications": {"type": "boolean", "description": "是否附带匹配该请假单的全部流程通知，默认 true。"},
            },
            "required": ["leaveId"],
            "additionalProperties": False,
        },
        "annotations": {"title": "请假详情与审批流程", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_zhxg_leave_notifications",
        "title": "请假全流程通知查询",
        "description": "只读查询请假/销假各环节系统通知（提交、审批通过/退回、销假提醒、销假通过）与未读数；传 notificationId 可读原文。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "minimum": 1, "maximum": 100, "description": "返回条数，默认 20。"},
                "onlyUnread": {"type": "boolean", "description": "是否只看未读通知，默认 false。"},
                "leaveId": {"type": "string", "maxLength": 64, "description": "可选：只看与指定请假单关联的流程通知。"},
                "notificationId": {"type": "string", "maxLength": 64, "description": "可选：查看单条通知详情原文。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "请假全流程通知查询", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_zhxg_leave_apply",
        "title": "发起请假 / 续假申请",
        "description": "发起智慧学工请假或续假（自动匹配请假类型并检查天数与未销假状态）。默认 dryRun=true 仅核对不提交；用户确认后传 dryRun=false 提交并返回最新状态与流程通知。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "startTime": {"type": "string", "pattern": DATETIME_RE, "description": "申请出校时间，格式 YYYY-MM-DD HH:MM。"},
                "endTime": {"type": "string", "pattern": DATETIME_RE, "description": "预计返校时间，格式 YYYY-MM-DD HH:MM。"},
                "reason": {"type": "string", "maxLength": 300, "description": "外出事由。"},
                "destination": {"type": "string", "maxLength": 200, "description": "外出地点。"},
                "category": {
                    "type": "string",
                    "enum": ["事假", "病假", "因公", "其他", "1", "2", "3", "4"],
                    "description": "请假类别，默认 事假。",
                },
                "phone": {"type": "string", "maxLength": 24, "description": "可选：联系电话，省略自动读取学工档案手机号。"},
                "parentNotified": {"type": "boolean", "description": "本人承诺家长已知悉并负责安全，须为 true（默认 true）。"},
                "leaveTypeCode": {"type": "string", "maxLength": 32, "description": "可选：时长匹配多个请假类型时指定类型代码。"},
                "extendLeaveId": {"type": "string", "maxLength": 64, "description": "可选：续假时传原请假单 leaveId。"},
                "saveDraft": {"type": "boolean", "description": "是否仅存草稿不提交审批，默认 false。"},
                "dryRun": {"type": "boolean", "description": "是否仅核对信息暂不提交，默认 true。"},
            },
            "required": ["startTime", "endTime", "reason", "destination"],
            "additionalProperties": False,
        },
        "annotations": {"title": "发起请假 / 续假申请", **WRITE_ACT_ANNOTATIONS},
    },
    {
        "name": "njfu_zhxg_leave_action",
        "title": "销假 / 撤回 / 撤销 / 删草稿",
        "description": "执行请假后续操作：report_back=销假 / submit_draft=提交草稿 / withdraw=撤回请假 / cancel=撤销请假 / delete_draft=删草稿 / withdraw_report_back=撤回销假 / cancel_report_back=撤销销假。默认 dryRun=true 仅核对不执行，用户确认后传 dryRun=false 执行并返回流程通知。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "report_back",
                        "submit_draft",
                        "withdraw",
                        "cancel",
                        "delete_draft",
                        "withdraw_report_back",
                        "cancel_report_back",
                    ],
                    "description": "要执行的操作类型。",
                },
                "leaveId": {"type": "string", "maxLength": 64, "description": "目标请假单 ID。"},
                "reportBackId": {"type": "string", "maxLength": 64, "description": "可选：销假单 ID（省略自动按请假单匹配）。"},
                "returnTime": {"type": "string", "pattern": DATETIME_RE, "description": "可选：销假时间 YYYY-MM-DD HH:MM（仅 report_back，省略取当前时间）。"},
                "saveDraft": {"type": "boolean", "description": "销假时是否仅存草稿，默认 false。"},
                "dryRun": {"type": "boolean", "description": "是否仅核对暂不执行，默认 true。"},
            },
            "required": ["action", "leaveId"],
            "additionalProperties": False,
        },
        "annotations": {"title": "销假 / 撤回 / 撤销 / 删草稿", **WRITE_ACT_ANNOTATIONS},
    },
    {
        "name": "njfu_lib_profile",
        "title": "图书借阅账户总览",
        "description": "自动单点登录图书借阅系统（findnjfu.libsp.cn），只读查询读者证状态、可借上限、当前在借数、欠费总额、违章数、借阅规则、书单及催还/到书通知。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "includeRules": {"type": "boolean", "description": "是否附带各分馆借阅规则，默认 true。"},
                "includeMessages": {"type": "boolean", "description": "是否附带图书馆催还/到书通知，默认 true。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "图书借阅账户总览", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_lib_loans",
        "title": "图书借阅记录与预约查询",
        "description": "只读查询图书借阅数据：current=当前在借与到期天数(默认) / history=历史借阅 / requests=预约与委托借书记录 / violations=违章记录。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {
                    "type": "string",
                    "enum": ["current", "history", "requests", "violations"],
                    "description": "查询类别，默认 current。",
                },
                "page": {"type": "integer", "minimum": 1, "maximum": 200, "description": "页码，默认 1。"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100, "description": "每页条数，默认 20。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "图书借阅记录与预约查询", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_lib_search",
        "title": "馆藏检索 / 热门榜 / 新书通报",
        "description": "只读检索全校馆藏图书（含实时在架可借册数与索书号），或查看热门借阅榜（mode=hot）与新书通报（mode=new）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["search", "hot", "new"], "description": "search=馆藏检索(默认) / hot=热门借阅 / new=新书通报。"},
                "query": {"type": "string", "maxLength": 120, "description": "检索关键词（mode=search 时必填）。"},
                "field": {
                    "type": "string",
                    "enum": ["keyword", "title", "author", "isbn", "callNo", "subject", "publisher"],
                    "description": "检索字段，默认 keyword。",
                },
                "onlyOnShelf": {"type": "boolean", "description": "是否只看当前在架可借图书，默认 false。"},
                "sortBy": {"type": "string", "enum": ["relevance", "publishYear", "loanCount"], "description": "排序方式，默认 relevance。"},
                "page": {"type": "integer", "minimum": 1, "maximum": 100, "description": "页码，默认 1。"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "description": "每页条数，默认 10。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "馆藏检索 / 热门榜 / 新书通报", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_lib_book_detail",
        "title": "图书详情与实时在架复本",
        "description": "只读查询单本图书书目详情及全校全部实体复本实时状态（分馆/书库位置、索书号、条码、在架或借出应还日期）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "recordId": {"type": "integer", "minimum": 1, "description": "书目 recordId（来自 njfu_lib_search 或 njfu_lib_loans）。"},
                "holdingsLimit": {"type": "integer", "minimum": 1, "maximum": 100, "description": "最多返回复本条数，默认 50。"},
            },
            "required": ["recordId"],
            "additionalProperties": False,
        },
        "annotations": {"title": "图书详情与实时在架复本", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_lib_action",
        "title": "在线续借与取消预约",
        "description": "执行图书借阅操作：renew=在线续借在借图书（不传 loanIds 则续借全部） / cancel_request=取消预约或委托借书。默认 dryRun=true 仅核对不执行，用户确认后传 dryRun=false 执行。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["renew", "cancel_request"], "description": "操作类型。"},
                "loanIds": {
                    "type": "array",
                    "items": {"type": "integer", "minimum": 1},
                    "maxItems": 30,
                    "description": "可选：要续借的 loanId 列表（仅 renew，省略续借全部在借）。",
                },
                "requestId": {"type": "integer", "minimum": 1, "description": "预约/委托请求 ID（仅 cancel_request）。"},
                "dryRun": {"type": "boolean", "description": "是否仅核对暂不执行，默认 true。"},
            },
            "required": ["action"],
            "additionalProperties": False,
        },
        "annotations": {"title": "在线续借与取消预约", **WRITE_ACT_ANNOTATIONS},
    },
    {
        "name": "njfu_icard_summary",
        "title": "一卡通账户与收支汇总",
        "description": "自动单点登录一卡通管理系统（icard.njfu.edu.cn），只读查询电子账户余额、卡片状态（正常/挂失/冻结）、自动圈存设置、脱敏银行卡号及指定日期区间总收入/总支出。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "dateFrom": {"type": "string", "pattern": DATE_RE, "description": "统计起始日期 YYYY-MM-DD，默认本月 1 日。"},
                "dateTo": {"type": "string", "pattern": DATE_RE, "description": "统计截止日期 YYYY-MM-DD，默认今天。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "一卡通账户与收支汇总", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_icard_bills",
        "title": "一卡通账单流水明细",
        "description": "只读查询一卡通每一笔付款、充值与退款详情（金额、交易后余额、商户、支付方式、POS 位置、交易与生效时间、订单号与备注），同时返回区间总收入/支出。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "dateFrom": {"type": "string", "pattern": DATE_RE, "description": "起始日期 YYYY-MM-DD，默认近 30 天。"},
                "dateTo": {"type": "string", "pattern": DATE_RE, "description": "截止日期 YYYY-MM-DD，默认今天。"},
                "type": {"type": "string", "maxLength": 20, "description": "类型：all(默认)/consume(消费)/recharge(充值)/refund(退款)/qr(二维码支付) 或数字类型 ID。"},
                "page": {"type": "integer", "minimum": 1, "maximum": 200, "description": "页码，默认 1。"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100, "description": "每页条数，默认 20。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "一卡通账单流水明细", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_icard_electricity",
        "title": "全三校区公寓电费实时查询",
        "description": "经一卡通缴费平台直连查询新庄、白马、淮安三校区学生公寓电表实时剩余电量（支持空调与照明分表同时查询）；不传 room 时返回各校区电费分组与楼栋列表。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "campus": {"type": "string", "maxLength": 20, "description": "可选：校区名称（新庄校区 / 白马校区 / 淮安校区）。"},
                "group": {"type": "string", "maxLength": 40, "description": "可选：电费分组名称（如 玄武公寓 / 其他公寓 / 研究生楼及9-13幢照明 / 杉苑 / 竹苑）。"},
                "feeitemId": {"type": "string", "maxLength": 16, "description": "可选：指定缴费项 ID（429/528/489/490/608/548）。"},
                "building": {"type": "string", "maxLength": 40, "description": "楼栋名称（如 9栋 / 09栋空调 / 学生公寓9幢 / 21栋 / 杉苑1幢 / 1号楼；查电费时必填）。"},
                "room": {"type": "string", "maxLength": 32, "description": "房间号（如 9301；不传则返回分组与楼栋列表）。"},
                "meter": {"type": "string", "enum": ["all", "ac", "light"], "description": "表计筛选：all=全部（默认，分表楼栋自动查空调+照明） / ac=仅空调 / light=仅照明。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "全三校区公寓电费实时查询", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_icard_charges",
        "title": "一卡通缴费订单、应缴费用与洗浴账户查询",
        "description": "只读查询一卡通缴费平台个人缴费订单记录（电费/洗浴/充值等）、校园应缴费用、在用缴费项目清单，以及可选传 showerPhone 查询本部公寓洗浴账户。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "page": {"type": "integer", "minimum": 1, "maximum": 50, "description": "订单页码，默认 1。"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "description": "每页订单条数，默认 20。"},
                "includeItems": {"type": "boolean", "description": "是否返回全校在用一卡通缴费项目目录，默认 false。"},
                "showerPhone": {"type": "string", "maxLength": 20, "description": "可选：传手机号同步查询本部公寓洗浴账户信息（返回中自动脱敏）。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "一卡通缴费订单、应缴费用与洗浴账户查询", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_badminton_status",
        "title": "淮安羽毛球预约账户与记录",
        "description": "自动单点登录淮安校区羽毛球场馆预约（haymq.njfu.edu.cn），只读查询本周/今日配额、剩余取消次数、爽约封禁状态、官方规则、我的预约、我的候补及预约通知。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "page": {"type": "integer", "minimum": 1, "maximum": 100, "description": "预约列表页码，默认 1。"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "description": "预约列表条数，默认 20。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "淮安羽毛球预约账户与记录", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_badminton_grid",
        "title": "淮安羽毛球场馆空场查询",
        "description": "只读查询淮安校区羽毛球馆开放日期及指定日期各场地实时空场网格（默认只显示学生可约场地，支持 onlyAvailable=true 仅看空闲时段）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "date": {"type": "string", "pattern": DATE_RE, "description": "日期 YYYY-MM-DD，省略查最近开放日。"},
                "courtId": {"type": "integer", "minimum": 1, "description": "可选：只看指定场地 ID。"},
                "onlyAvailable": {"type": "boolean", "description": "是否仅返回当前可约（AVAILABLE）时段，默认 false。"},
                "studentOnly": {"type": "boolean", "description": "是否过滤教工专属场地，默认 true。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "淮安羽毛球场馆空场查询", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_badminton_action",
        "title": "淮安羽毛球预约 / 取消 / 候补",
        "description": "执行淮安羽毛球场馆全流程操作：book=预约场地 / cancel=取消预约 / join_waitlist=加入候补 / cancel_waitlist=取消候补 / confirm_waitlist=确认候补 / read_notifications=通知全部已读。默认 dryRun=true 仅核对不执行，用户确认后传 dryRun=false 执行。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["book", "cancel", "join_waitlist", "cancel_waitlist", "confirm_waitlist", "read_notifications"],
                    "description": "操作类型。",
                },
                "courtId": {"type": "integer", "minimum": 1, "description": "场地 ID（book / join_waitlist 必填）。"},
                "date": {"type": "string", "pattern": DATE_RE, "description": "预约日期 YYYY-MM-DD（book / join_waitlist 必填）。"},
                "slots": {
                    "type": "array",
                    "items": {"type": "string", "maxLength": 20},
                    "maxItems": 4,
                    "description": "时段数组，如 [\"18:15-19:15\"]（book / join_waitlist 必填）。",
                },
                "bookingId": {"type": "integer", "minimum": 1, "description": "预约记录 ID（cancel 必填）。"},
                "waitlistId": {"type": "integer", "minimum": 1, "description": "候补记录 ID（cancel_waitlist / confirm_waitlist 必填）。"},
                "dryRun": {"type": "boolean", "description": "是否仅核对暂不执行，默认 true。"},
            },
            "required": ["action"],
            "additionalProperties": False,
        },
        "annotations": {"title": "淮安羽毛球预约 / 取消 / 候补", **WRITE_ACT_ANNOTATIONS},
    },
    {
        "name": "njfu_bus_schedules",
        "title": "白马班车时刻表与座位查询",
        "description": "自动单点登录白马班车预约（apaas.njfu.edu.cn/app/139），只读查询指定日期双向（新庄到白马/白马到新庄）可约发车时间；mode=friday_free 时同时返回周五免费班车全部座位号。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["regular", "friday_free"], "description": "regular=常规学生乘坐预约(默认) / friday_free=周五免费乘坐预约。"},
                "date": {"type": "string", "pattern": DATE_RE, "description": "乘车日期 YYYY-MM-DD，默认今天。"},
                "direction": {"type": "string", "enum": list(BUS_DIRECTIONS), "description": "可选：班次方向（新庄到白马 / 白马到新庄），省略查双向。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "白马班车时刻表与座位查询", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_bus_records",
        "title": "白马班车预约记录与流程待办",
        "description": "只读查询本人白马班车预约记录（常规/周五免费）及流程中心全视图（待办 todo、我发起 start、我处理 handle、抄送 cc 与未读数）；传 instanceId 可查审批流日志。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "scope": {
                    "type": "string",
                    "enum": ["all", "regular", "friday_free", "todo", "start", "handle", "cc"],
                    "description": "查询范围，默认 all（汇总全部）。",
                },
                "page": {"type": "integer", "minimum": 1, "maximum": 100, "description": "页码，默认 1。"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "description": "每页条数，默认 20。"},
                "instanceId": {"type": "string", "maxLength": 64, "description": "可选：查询指定审批流程实例的节点日志。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "白马班车预约记录与流程待办", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_bus_action",
        "title": "白马班车预约 / 周五免费预约 / 取消",
        "description": "执行白马班车预约全流程：book_regular=常规学生班车预约 / book_friday_free=周五免费班车预约（含选座与审批流） / cancel=取消预约。默认 dryRun=true 仅核对不提交，用户确认后传 dryRun=false 提交。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["book_regular", "book_friday_free", "cancel"], "description": "操作类型。"},
                "date": {"type": "string", "pattern": DATE_RE, "description": "乘车日期 YYYY-MM-DD（预约时必填；friday_free 须为周五）。"},
                "direction": {"type": "string", "enum": list(BUS_DIRECTIONS), "description": "班次方向：新庄到白马 / 白马到新庄（预约时必填）。"},
                "departureTime": {"type": "string", "maxLength": 20, "description": "发车时间，如 16:30（预约时必填，可先查 njfu_bus_schedules）。"},
                "phone": {"type": "string", "maxLength": 24, "description": "可选：手机号，省略自动从校园档案联动获取。"},
                "seatNo": {"type": "string", "maxLength": 8, "description": "座位号如 01-46（book_friday_free 必填）。"},
                "reason": {"type": "string", "maxLength": 300, "description": "申请理由（book_friday_free 必填）。"},
                "feedback": {"type": "string", "maxLength": 300, "description": "可选：意见反馈（仅 book_regular）。"},
                "recordId": {"type": "string", "maxLength": 64, "description": "预约记录 ID（cancel 必填）。"},
                "mode": {"type": "string", "enum": ["regular", "friday_free"], "description": "取消时指定所属表单类型，默认 regular。"},
                "dryRun": {"type": "boolean", "description": "是否仅核对暂不提交，默认 true。"},
            },
            "required": ["action"],
            "additionalProperties": False,
        },
        "annotations": {"title": "白马班车预约 / 周五免费预约 / 取消", **WRITE_ACT_ANNOTATIONS},
    },
    {
        "name": "njfu_seat_status",
        "title": "图书馆学习时长与预约状态统计",
        "description": "经官方 WebVPN 只读查询本人图书馆信用分、当前有效预约、历史记录及区间学习时长统计（总小时数、有效次数、打卡天数、最长连续天数、按日/周/月/区域分布）。默认快速统计不发额外明细请求；传入 deductTempLeave=true 时可温和限频核对操作流水扣除成对暂离时长（已核对记录自动本地缓存，单次最多新查 10 条）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "dateFrom": {"type": "string", "pattern": DATE_RE, "description": "统计起始日期 YYYY-MM-DD，默认近 90 天。"},
                "dateTo": {"type": "string", "pattern": DATE_RE, "description": "统计截止日期 YYYY-MM-DD，默认今天。"},
                "includeStats": {"type": "boolean", "description": "是否返回学习时长汇总统计（studyStats），默认 true。"},
                "deductTempLeave": {"type": "boolean", "description": "是否核对操作流水扣除成对暂离时长（默认 false；开启后单次最多新查 10 条未缓存记录以控制访问频率）。"},
                "page": {"type": "integer", "minimum": 1, "maximum": 50, "description": "历史记录页码，默认 1。"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200, "description": "每页返回条数，默认 50。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "图书馆学习时长与预约状态统计", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_seat_rooms",
        "title": "图书馆座位与余座查询",
        "description": "经官方 WebVPN 只读查询图书馆各楼层与阅览区实时余座；传入 floor/roomName 与位置偏好（如 靠窗/南侧靠窗/北侧靠窗/角落/安静/中部）、座位号或起止时间时，可进一步查看具体空闲座位与空闲时段（仅查询，不支持选座或预约）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "floor": {"type": "string", "maxLength": 40, "description": "可选：楼层关键词（如 二层 / 三楼夹层 / 七层）。"},
                "roomName": {"type": "string", "maxLength": 40, "description": "可选：阅览区名称关键词（如 二层A区 / 七层北侧 / 七层南侧）。"},
                "date": {"type": "string", "pattern": DATE_RE, "description": "可选：查询日期 YYYY-MM-DD，默认今天。"},
                "seatName": {"type": "string", "maxLength": 40, "description": "可选：座位号关键词（如 7F-A001）。"},
                "preference": {"type": "string", "maxLength": 40, "description": "可选：位置偏好（靠窗 / 南侧靠窗 / 北侧靠窗 / 西侧靠窗 / 东侧靠窗 / 角落 / 安静 / 中部）。"},
                "startTime": {"type": "string", "pattern": TIME_RE, "description": "可选：期望开始时间 HH:MM（须与 endTime 同传）。"},
                "endTime": {"type": "string", "pattern": TIME_RE, "description": "可选：期望结束时间 HH:MM（须与 startTime 同传）。"},
                "onlyAvailable": {"type": "boolean", "description": "查询具体座位时是否仅返回可用座位，默认 false。"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200, "description": "查询具体座位时最多返回座位数，默认 40。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "图书馆座位与余座查询", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_lib_spaces",
        "title": "图书馆研修间与空间查询",
        "description": "经官方 WebVPN 只读查询图书馆 5F 研修间与投影仪空间实时空闲时段、人数/时长规则及个人预约记录（仅查询，不预约）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["study_room", "projector"], "description": "空间类型：study_room=研修间（默认） / projector=投影仪。"},
                "date": {"type": "string", "pattern": DATE_RE, "description": "查询日期 YYYY-MM-DD，默认今天。"},
                "keyword": {"type": "string", "maxLength": 40, "description": "可选：房间号或名称关键词（如 8A505）。"},
                "startTime": {"type": "string", "pattern": TIME_RE, "description": "可选：期望开始时间 HH:MM（须与 endTime 同传）。"},
                "endTime": {"type": "string", "pattern": TIME_RE, "description": "可选：期望结束时间 HH:MM（须与 startTime 同传）。"},
                "onlyAvailable": {"type": "boolean", "description": "是否仅返回当前有空余时段的空间，默认 false。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "图书馆研修间与空间查询", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_teacher_search",
        "title": "官方教师主页检索",
        "description": "公开检索南京林业大学官方教师主页（无需登录）：按姓名、学院、学科或职称搜索教师列表，或传入 profileUrl 查看完整个人简介、研究方向与邮箱。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "maxLength": 40, "description": "可选：教师姓名关键词。"},
                "department": {"type": "string", "maxLength": 60, "description": "可选：学院或单位名称关键词。"},
                "discipline": {"type": "string", "maxLength": 60, "description": "可选：学科或招生专业关键词。"},
                "title": {"type": "string", "maxLength": 30, "description": "可选：职称关键词（如 教授 / 副教授 / 讲师）。"},
                "profileUrl": {"type": "string", "maxLength": 300, "description": "可选：教师主页 URL（teacher.njfu.edu.cn），传入后直接读取完整简介。"},
                "page": {"type": "integer", "minimum": 1, "maximum": 50, "description": "页码，默认 1。"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "description": "每页条数，默认 16。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "官方教师主页检索", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_xz_badminton_status",
        "title": "新庄 / 白马校区羽毛球馆状态与预约记录",
        "description": "只读查询新庄校区或白马校区羽毛球馆开放公告、下周可约日期范围、个人预约记录与系统通知（campus=xinzhuang 默认新庄，campus=baima 查白马）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "campus": {"type": "string", "enum": ["xinzhuang", "baima"], "description": "校区：xinzhuang=新庄校区(默认) / baima=白马校区。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "新庄 / 白马校区羽毛球馆状态与预约记录", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_xz_badminton_grid",
        "title": "新庄 / 白马校区羽毛球场地余量查询",
        "description": "只读查询新庄校区（羽毛球馆 1-9 号场 / 综合羽毛球馆 10-15 号场）或白马校区羽毛球馆指定日期各时段余量与费用（默认查下周一）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "campus": {"type": "string", "enum": ["xinzhuang", "baima"], "description": "校区：xinzhuang=新庄校区(默认) / baima=白马校区。"},
                "date": {"type": "string", "pattern": DATE_RE, "description": "日期 YYYY-MM-DD，省略默认查下周一。"},
                "venue": {"type": "string", "maxLength": 30, "description": "可选：馆区或场地号筛选（羽毛球馆 / 综合羽毛球馆 / 场地号如 3）。"},
                "onlyAvailable": {"type": "boolean", "description": "是否仅返回可预约场地，默认 false。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "新庄 / 白马校区羽毛球场地余量查询", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_xz_badminton_action",
        "title": "新庄 / 白马校区羽毛球预约 / 取消",
        "description": "预约或取消新庄校区或白马校区羽毛球场地：book=预约场地 / cancel=取消预约。默认 dryRun=true 仅核对不提交，用户确认后传 dryRun=false 提交。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "campus": {"type": "string", "enum": ["xinzhuang", "baima"], "description": "校区：xinzhuang=新庄校区(默认) / baima=白马校区。"},
                "action": {"type": "string", "enum": ["book", "cancel"], "description": "操作类型：book / cancel。"},
                "date": {"type": "string", "pattern": DATE_RE, "description": "预约日期 YYYY-MM-DD（book 必填）。"},
                "startTime": {"type": "string", "maxLength": 20, "description": "时段开始时间如 17:15（book 必填）。"},
                "courtNo": {"type": "string", "maxLength": 8, "description": "场地号（book 必填，新庄为 1-15）。"},
                "reservationId": {"type": "string", "maxLength": 64, "description": "预约记录 ID（cancel 必填，可先查 njfu_xz_badminton_status）。"},
                "dryRun": {"type": "boolean", "description": "是否仅核对暂不提交，默认 true。"},
            },
            "required": ["action"],
            "additionalProperties": False,
        },
        "annotations": {"title": "新庄 / 白马校区羽毛球预约 / 取消", **WRITE_ACT_ANNOTATIONS},
    },
    {
        "name": "njfu_sjyr_profile",
        "title": "实践育人「青林」第二课堂学时与荣誉",
        "description": "只读查询「青林」实践育人平台个人档案、六大类第二课堂学时进度（社会实践/志愿服务/劳动教育/文化活动/文体竞赛/社会工作）、学时明细、荣誉证书与已加入社团。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "includeRules": {"type": "boolean", "description": "是否附带学分认定规则与分类配置，默认 false。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "实践育人「青林」第二课堂学时与荣誉", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_sjyr_activities",
        "title": "实践育人「青林」活动与社团检索",
        "description": "只读查询「青林」实践育人平台：all=活动大厅 / my=我的活动报名 / detail=活动详情（需传 activityId） / clubs=社团列表 / notices=平台公告。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "scope": {"type": "string", "enum": ["all", "my", "detail", "clubs", "notices"], "description": "查询范围，默认 all。"},
                "keyword": {"type": "string", "maxLength": 80, "description": "可选：活动或社团名称关键词。"},
                "category": {"type": "string", "maxLength": 40, "description": "可选：活动类别名称或编号（如 志愿服务 / 社会实践 / 文化活动）。"},
                "campus": {"type": "string", "maxLength": 20, "description": "可选：校区名称或编号（新庄校区 / 白马校区 / 淮安校区）。"},
                "status": {"type": "string", "maxLength": 16, "description": "可选：活动状态码筛选。"},
                "activityId": {"type": "string", "maxLength": 32, "description": "活动 ID（scope=detail 必填）。"},
                "page": {"type": "integer", "minimum": 1, "maximum": 50, "description": "页码，默认 1。"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "description": "每页条数，默认 12。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "实践育人「青林」活动与社团检索", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_sjyr_register",
        "title": "实践育人「青林」活动报名",
        "description": "报名「青林」实践育人平台第二课堂活动。默认 dryRun=true 先核对活动信息与报名条件不提交，用户确认后传 dryRun=false 提交报名。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "activityId": {"type": "string", "maxLength": 32, "description": "必填：活动 ID（可先用 njfu_sjyr_activities 检索）。"},
                "formData": {"type": "object", "description": "可选：活动自定义报名表单字段键值对。"},
                "dryRun": {"type": "boolean", "description": "是否仅核对暂不提交，默认 true。"},
            },
            "required": ["activityId"],
            "additionalProperties": False,
        },
        "annotations": {"title": "实践育人「青林」活动报名", **WRITE_ACT_ANNOTATIONS},
    },
    {
        "name": "njfu_repair_records",
        "title": "一站式在线报修记录查询",
        "description": "只读查询一站式在线报修（新庄校区）我发起的报修、待办、已办、抄送记录，或传 instanceId 查看单条报修处理流转日志。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "scope": {"type": "string", "enum": ["all", "start", "todo", "handle", "cc"], "description": "查询范围，默认 all。"},
                "page": {"type": "integer", "minimum": 1, "maximum": 50, "description": "页码，默认 1。"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "description": "每页条数，默认 20。"},
                "instanceId": {"type": "string", "maxLength": 64, "description": "可选：报修流程实例 ID，传入后返回完整处理日志。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "一站式在线报修记录查询", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_repair_submit",
        "title": "提交一站式在线报修",
        "description": "提交新庄校区一站式校园在线报修（支持附带本机故障图片）。默认 dryRun=true 先核对不提交，用户确认后传 dryRun=false 提交。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "location": {"type": "string", "maxLength": 160, "description": "必填：报修地点（仅限新庄校区，如 某宿舍楼某室 / 某教学楼某教室）。"},
                "description": {"type": "string", "maxLength": 600, "description": "必填：需维修问题描述。"},
                "phone": {"type": "string", "maxLength": 24, "description": "可选：联系方式，省略时尝试自动读取校园账号手机号。"},
                "imagePath": {"type": "string", "maxLength": 400, "description": "可选：本机现场故障图片路径（提交时自动上传；学校表单要求附图片）。"},
                "dryRun": {"type": "boolean", "description": "是否仅核对暂不提交，默认 true。"},
            },
            "required": ["location", "description"],
            "additionalProperties": False,
        },
        "annotations": {"title": "提交一站式在线报修", **WRITE_ACT_ANNOTATIONS},
    },
    {
        "name": "njfu_ehall_tasks",
        "title": "融合门户我的任务（全校统一待办）",
        "description": "只读查询融合门户任务中心的全校统一待阅办、已阅办、我的申请与流程跟踪，并默认合并 aPaaS 流程平台待办/已发起事项。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "scope": {"type": "string", "enum": ["all", "todo", "done", "apply", "track"], "description": "查询范围，默认 all。"},
                "page": {"type": "integer", "minimum": 1, "maximum": 50, "description": "页码，默认 1。"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "description": "每页条数，默认 20。"},
                "includeApaas": {"type": "boolean", "description": "是否同时汇总全校 aPaaS 流程平台待办/申请，默认 true。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "融合门户我的任务（全校统一待办）", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_ehall_schedule",
        "title": "融合门户我的日程",
        "description": "只读查询融合门户「我的日程」指定日期范围内的个人与共享日历日程及日程分类（默认本周一至未来 30 天）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "startDate": {"type": "string", "pattern": DATE_RE, "description": "可选：起始日期 YYYY-MM-DD，默认本周一。"},
                "endDate": {"type": "string", "pattern": DATE_RE, "description": "可选：截止日期 YYYY-MM-DD，默认未来 30 天。"},
                "includeCategories": {"type": "boolean", "description": "是否返回日程分类列表，默认 true。"},
                "includeIcs": {"type": "boolean", "description": "是否查询 ICS 日历订阅信息，默认 false。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "融合门户我的日程", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_ehall_email",
        "title": "校内邮箱未读与收件摘要",
        "description": "只读查询融合门户校内邮箱绑定状态、未读邮件数与近期收件摘要（未绑定邮箱时返回明确提示）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "description": "最多返回邮件条数，默认 20。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "校内邮箱未读与收件摘要", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_chaoxing_query",
        "title": "超星泛雅 / 水杉一体化教学云平台",
        "description": "只读查询超星泛雅与水杉一体化教学平台：courses=课程列表(默认) / works=课程作业与考试(含未交统计) / notices=学习通知。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "scope": {"type": "string", "enum": ["courses", "works", "notices"], "description": "查询范围，默认 courses。"},
                "courseName": {"type": "string", "maxLength": 80, "description": "可选：按课程名或教师关键词筛选。"},
                "courseId": {"type": "string", "maxLength": 40, "description": "可选：按精确 courseId 筛选。"},
                "includeEnded": {"type": "boolean", "description": "是否包含已结课课程，默认 false。"},
                "onlyPending": {"type": "boolean", "description": "仅看未交/待完成作业（仅 works），默认 false。"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "description": "返回条数上限，默认 20。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "超星泛雅 / 水杉一体化教学云平台", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_zzdy_query",
        "title": "可信电子凭证平台（WebVPN）",
        "description": "经官方 WebVPN 只读查询可信电子凭证平台：all=总览(默认) / templates=可办理证明模板 / downloads=下载记录 / certificates=本人荣誉证书 / orders=自助打印订单。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "scope": {"type": "string", "enum": ["all", "templates", "downloads", "certificates", "orders"], "description": "查询范围，默认 all。"},
                "page": {"type": "integer", "minimum": 1, "maximum": 50, "description": "页码，默认 1。"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "description": "每页条数，默认 20。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "可信电子凭证平台", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_pay_query",
        "title": "学生收费 / 财务查询",
        "description": "只读查询学生收费与财务平台（国密 v2 加密通道）：all=个人信息与待缴学杂费总览(默认) / fees=待缴学杂费 / user=财务绑定信息 / bill=按单号查账单明细。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "scope": {"type": "string", "enum": ["all", "fees", "user", "bill"], "description": "查询范围，默认 all。"},
                "billNo": {"type": "string", "maxLength": 64, "description": "账单/订单单号（scope=bill 时必填）。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "学生收费 / 财务查询", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_pingjia_list",
        "title": "本科教学质量评价查询",
        "description": "只读查询本科教学质量评价系统：tasks=历次评教任务 / courses=某任务待评与已评课程列表、是否要求统一总提交及动态得分区间名额规则(默认) / rubric=单门课程评分指标与打分项 / questionnaires=学生满意度调查问卷。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "scope": {"type": "string", "enum": ["tasks", "courses", "rubric", "questionnaires"], "description": "查询范围，默认 courses。"},
                "taskId": {"type": "string", "maxLength": 64, "description": "可选：评教任务 taskId，默认自动选当前进行中任务。"},
                "semester": {"type": "string", "pattern": SEMESTER_RE, "description": "可选：按学年学期筛选，如 2026-2027-1。"},
                "courseEvalId": {"type": "string", "maxLength": 64, "description": "可选：单门待评课程的 courseEvalId（仅 rubric）。"},
                "onlyPending": {"type": "boolean", "description": "是否仅返回尚未评教保存的课程（仅 courses），默认 false。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "本科教学质量评价查询", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_pingjia_submit",
        "title": "本科教学质量评价提交（评教）",
        "description": "提交本科课程评教：submit_all=传入全部课程总分(20-100)，自动精准编排细则（锁死「老师是否上课=是」、防全同与防跨区间）、校验动态得分区间名额并批量保存+总提交(推荐) / evaluate_course=保存单门草稿 / finalize_task=校验区间后总提交全部已存草稿（提交后不可修改）。默认 dryRun=true。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["submit_all", "evaluate_course", "finalize_task"], "description": "操作类型：submit_all（批量填分+校验区间+总提交，推荐）/ evaluate_course（单门草稿）/ finalize_task（总提交），默认 evaluate_course。"},
                "taskId": {"type": "string", "maxLength": 64, "description": "可选：评教任务 taskId，省略自动选当前进行中任务。"},
                "semester": {"type": "string", "pattern": SEMESTER_RE, "description": "可选：学年学期。"},
                "scores": {"type": "object", "description": "仅 submit_all：每门课程的目标总分映射（20-100），键支持 courseEvalId 或课程名（未传课程自动沿用服务端已保存草稿分）。"},
                "courseEvalId": {"type": "string", "maxLength": 64, "description": "待评课程的 courseEvalId（evaluate_course 时与 courseName 二选一）。"},
                "courseName": {"type": "string", "maxLength": 100, "description": "待评课程名称或教师关键词（evaluate_course 时与 courseEvalId 二选一）。"},
                "preset": {"type": "string", "enum": ["excellent", "good", "average", "poor"], "description": "单门未传 targetScore 时的打分档位预设，默认 excellent。"},
                "targetScore": {"type": "number", "minimum": 20, "maximum": 100, "description": "仅 evaluate_course：目标总分（20-100），传入后精确求解各指标组合逼近该分且不跨分数段边界。"},
                "comment": {"type": "string", "maxLength": 500, "description": "可选：主观评语内容（留空时自动按分值补齐必填评语）。"},
                "itemChoices": {"type": "object", "description": "可选：按指标 zbid 精确指定某项选项或评语（仅 evaluate_course，覆盖 preset/targetScore）。"},
                "avoidIdentical": {"type": "boolean", "description": "避免所有打分项完全同档以通过校验，默认 true。"},
                "dryRun": {"type": "boolean", "description": "默认 true（仅核对不提交）；用户确认后传 false 正式写入。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "本科教学质量评价提交", **WRITE_ACT_ANNOTATIONS},
    },
    {
        "name": "njfu_sjjx_query",
        "title": "实践教学综合管理平台",
        "description": "只读查询实践教学综合管理平台：overview=子平台总览(毕业论文/大创/学科竞赛，默认) / cxcy=大学生创新训练(大创)项目、季度报告、中期、结题与成果 / xkjs=学科竞赛通知与资讯（默认仅拉 notices 最快，可按 section 扩展） / messages=大创系统站内信。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "scope": {"type": "string", "enum": ["overview", "cxcy", "xkjs", "messages"], "description": "查询范围，默认 overview。"},
                "section": {
                    "type": "string",
                    "enum": ["notices", "promotions", "news", "all"],
                    "description": "仅 scope=xkjs 时生效：notices=竞赛通知(默认，最快) / promotions=竞赛宣传 / news=竞赛新闻 / all=全部栏目。",
                },
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "description": "每类返回条数上限，默认 20。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "实践教学综合管理平台", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_art_events",
        "title": "艺术演出 / 室内活动查询",
        "description": "只读查询学校艺术演出与剧场室内活动：不传 eventId 返回演出列表及可约状态；传 eventId 返回该场演出详情、限选座位数、余座与本人已选座位。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "eventId": {"type": "integer", "minimum": 1, "maximum": 99999999, "description": "可选：演出活动 ID，传入时查该场详情与余座。"},
                "page": {"type": "integer", "minimum": 1, "maximum": 50, "description": "页码，默认 1。"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "description": "每页条数，默认 20。"},
                "onlyBookable": {"type": "boolean", "description": "是否仅看当前可预约场次，默认 false。"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "艺术演出 / 室内活动查询", **READ_ONLY_ANNOTATIONS},
    },
    {
        "name": "njfu_art_action",
        "title": "艺术演出选座预约 / 退座",
        "description": "艺术演出选座预约（book）或退座取消（cancel），默认 dryRun=true。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["book", "cancel"], "description": "book=选座预约 / cancel=退座取消。"},
                "eventId": {"type": "integer", "minimum": 1, "maximum": 99999999, "description": "演出活动 ID。"},
                "seatIds": {
                    "type": "array",
                    "items": {"type": "integer", "minimum": 1, "maximum": 99999999},
                    "maxItems": 20,
                    "description": "待预约座位 ID 列表（action=book 时必填）。",
                },
                "dryRun": {"type": "boolean", "description": "默认 true（仅核对不提交）；用户确认后传 false 正式提交。"},
            },
            "required": ["action", "eventId"],
            "additionalProperties": False,
        },
        "annotations": {"title": "艺术演出选座预约 / 退座", **WRITE_ACT_ANNOTATIONS},
    },
]

TOOL_BY_NAME: dict[str, dict[str, Any]] = {t["name"]: t for t in TOOLS}


def _validate_value(val: Any, schema: dict[str, Any], path: str, errs: list[str]) -> None:
    stype = schema.get("type")
    if stype == "string":
        if not isinstance(val, str):
            errs.append(f"{path} 须为字符串")
            return
        if CONTROL_RE.search(val):
            errs.append(f"{path} 含非法控制字符")
        if "maxLength" in schema and len(val) > schema["maxLength"]:
            errs.append(f"{path} 长度超限（最大 {schema['maxLength']}）")
        if "enum" in schema and val not in schema["enum"]:
            errs.append(f"{path} 仅支持 {' / '.join(schema['enum'])}")
        if "pattern" in schema and not re.match(schema["pattern"], val):
            errs.append(f"{path} 格式不合法")
    elif stype == "integer":
        if isinstance(val, bool) or not isinstance(val, int):
            errs.append(f"{path} 须为整数")
            return
        if "minimum" in schema and val < schema["minimum"]:
            errs.append(f"{path} 不能小于 {schema['minimum']}")
        if "maximum" in schema and val > schema["maximum"]:
            errs.append(f"{path} 不能大于 {schema['maximum']}")
    elif stype == "number":
        if isinstance(val, bool) or not isinstance(val, (int, float)) or math.isnan(val) or math.isinf(val):
            errs.append(f"{path} 须为有效数字")
            return
        if "minimum" in schema and val < schema["minimum"]:
            errs.append(f"{path} 不能小于 {schema['minimum']}")
        if "maximum" in schema and val > schema["maximum"]:
            errs.append(f"{path} 不能大于 {schema['maximum']}")
    elif stype == "boolean":
        if not isinstance(val, bool):
            errs.append(f"{path} 须为布尔值")
    elif stype == "object":
        if not isinstance(val, dict):
            errs.append(f"{path} 须为对象")
            return
    elif stype == "array":
        if not isinstance(val, list):
            errs.append(f"{path} 须为数组")
            return
        if "maxItems" in schema and len(val) > schema["maxItems"]:
            errs.append(f"{path} 元素过多（最多 {schema['maxItems']}）")
        item_schema = schema.get("items")
        if item_schema:
            for idx, elem in enumerate(val):
                _validate_value(elem, item_schema, f"{path}[{idx}]", errs)


def validate_tool_args(tool: dict[str, Any], args: Any) -> dict[str, Any]:
    if not isinstance(args, dict):
        raise InvalidArgumentError("arguments 须为 JSON 对象")
    schema = tool["inputSchema"]
    props = schema.get("properties") or {}
    errs: list[str] = []

    for req in schema.get("required") or ():
        if req not in args or args[req] is None:
            errs.append(f"缺少必填参数 {req}")
    for k, v in args.items():
        if k not in props:
            errs.append(f"未知参数 {k}")
            continue
        if v is None:
            continue
        _validate_value(v, props[k], k, errs)
    if errs:
        raise InvalidArgumentError("参数无效：" + "；".join(errs))

    name = tool["name"]
    if name == "njfu_jw_page" and "path" in args:
        validate_safe_jwxt_path(args["path"])
    elif name == "njfu_login_begin":
        has_u = bool(args.get("studentNo"))
        has_p = bool(args.get("password"))
        if has_u != has_p:
            raise InvalidArgumentError("studentNo 与 password 必须同时提供或同时省略")
    elif name == "njfu_jw_classrooms":
        has_wd = args.get("weekday") is not None
        has_sl = args.get("slot") is not None
        if has_wd != has_sl:
            raise InvalidArgumentError("weekday 与 slot 必须同时提供或同时省略")
    elif name == "njfu_jw_lookup_schedule" and not str(args.get("query") or "").strip():
        raise InvalidArgumentError("query 不能为空白")
    elif name == "njfu_lib_search" and (args.get("mode") or "search") == "search" and not str(args.get("query") or "").strip():
        raise InvalidArgumentError("mode=search 时 query 不能为空")
    elif name == "njfu_lib_action" and args.get("action") == "cancel_request" and args.get("requestId") is None:
        raise InvalidArgumentError("action=cancel_request 时必须提供 requestId")
    elif name == "njfu_badminton_action":
        act = args.get("action")
        if act in ("book", "join_waitlist") and not (args.get("courtId") and args.get("date") and args.get("slots")):
            raise InvalidArgumentError(f"action={act} 时必须提供 courtId、date 与 slots")
        if act == "cancel" and args.get("bookingId") is None:
            raise InvalidArgumentError("action=cancel 时必须提供 bookingId")
        if act in ("cancel_waitlist", "confirm_waitlist") and args.get("waitlistId") is None:
            raise InvalidArgumentError(f"action={act} 时必须提供 waitlistId")
    elif name == "njfu_bus_action":
        act = args.get("action")
        if act in ("book_regular", "book_friday_free") and not (args.get("date") and args.get("direction") and args.get("departureTime")):
            raise InvalidArgumentError(f"action={act} 时必须提供 date、direction 与 departureTime")
        if act == "book_friday_free" and not (args.get("seatNo") and str(args.get("reason") or "").strip()):
            raise InvalidArgumentError("action=book_friday_free 时必须提供 seatNo 与 reason")
        if act == "cancel" and not str(args.get("recordId") or "").strip():
            raise InvalidArgumentError("action=cancel 时必须提供 recordId")
    elif name in ("njfu_seat_rooms", "njfu_lib_spaces"):
        has_s = bool(args.get("startTime"))
        has_e = bool(args.get("endTime"))
        if has_s != has_e:
            raise InvalidArgumentError("startTime 与 endTime 必须同时提供或同时省略")
    elif name == "njfu_xz_badminton_action":
        act = args.get("action")
        if act == "book" and not (args.get("date") and args.get("startTime") and args.get("courtNo")):
            raise InvalidArgumentError("action=book 时必须提供 date、startTime 与 courtNo")
        if act == "cancel" and not str(args.get("reservationId") or "").strip():
            raise InvalidArgumentError("action=cancel 时必须提供 reservationId")
    elif name == "njfu_sjyr_activities" and args.get("scope") == "detail" and not str(args.get("activityId") or "").strip():
        raise InvalidArgumentError("scope=detail 时必须提供 activityId")
    elif name == "njfu_sjyr_register" and not str(args.get("activityId") or "").strip():
        raise InvalidArgumentError("activityId 不能为空")
    elif name == "njfu_repair_submit":
        if not str(args.get("location") or "").strip() or not str(args.get("description") or "").strip():
            raise InvalidArgumentError("location 与 description 不能为空白")
    elif name == "njfu_pay_query" and args.get("scope") == "bill" and not str(args.get("billNo") or "").strip():
        raise InvalidArgumentError("scope=bill 时必须提供 billNo")
    elif name == "njfu_pingjia_submit":
        if (args.get("action") or "evaluate_course") == "evaluate_course":
            if not str(args.get("courseEvalId") or "").strip() and not str(args.get("courseName") or "").strip():
                raise InvalidArgumentError("action=evaluate_course 时必须提供 courseEvalId 或 courseName")
    elif name == "njfu_art_action" and args.get("action") == "book" and not args.get("seatIds"):
        raise InvalidArgumentError("action=book 时必须提供非空 seatIds")
    elif name == "njfu_jw_certificate_action" and args.get("action") == "generate":
        if not str(args.get("manageId") or "").strip() and not str(args.get("certType") or "").strip():
            raise InvalidArgumentError("action=generate 时必须提供 manageId 或 certType")

    return args


class CampusService:
    """南京林业大学校园统一服务门面。"""

    def __init__(
        self,
        *,
        paths: Optional[ConfigPaths] = None,
        auth: Optional[UiaAuthManager] = None,
        jwxt: Optional[JwxtAdapter] = None,
        ehall: Optional[EhallAdapter] = None,
        zhxg: Optional[ZhxgAdapter] = None,
        library: Optional[LibraryAdapter] = None,
        icard: Optional[IcardAdapter] = None,
        badminton: Optional[BadmintonAdapter] = None,
        bus: Optional[BusAdapter] = None,
        libseat: Optional[LibseatAdapter] = None,
        teacher: Optional[TeacherAdapter] = None,
        sports: Optional[SportsAdapter] = None,
        bmsports: Optional[SportsAdapter] = None,
        sjyr: Optional[SjyrAdapter] = None,
        repair: Optional[RepairAdapter] = None,
        chaoxing: Optional[ChaoxingAdapter] = None,
        zzdy: Optional[ZzdyAdapter] = None,
        pay: Optional[PayAdapter] = None,
        pingjia: Optional[PingjiaAdapter] = None,
        sjjx: Optional[SjjxAdapter] = None,
        art: Optional[ArtAdapter] = None,
    ) -> None:
        self.paths = paths or get_paths()
        self.auth = auth or UiaAuthManager(self.paths)
        self.jwxt = jwxt or JwxtAdapter(self.auth)
        self.ehall = ehall or EhallAdapter(self.auth)
        self.zhxg = zhxg or ZhxgAdapter(self.auth)
        self.library = library or LibraryAdapter(self.auth)
        self.icard = icard or IcardAdapter(self.auth)
        self.badminton = badminton or BadmintonAdapter(self.auth)
        self.bus = bus or BusAdapter(self.auth)
        self.libseat = libseat or LibseatAdapter(self.auth)
        self.teacher = teacher or TeacherAdapter()
        self.sports = sports or SportsAdapter(self.auth, campus="xinzhuang")
        self.bmsports = bmsports or SportsAdapter(self.auth, campus="baima")
        self.sjyr = sjyr or SjyrAdapter(self.auth)
        self.repair = repair or RepairAdapter(self.auth)
        self.chaoxing = chaoxing or ChaoxingAdapter(self.auth)
        self.zzdy = zzdy or ZzdyAdapter(self.auth)
        self.pay = pay or PayAdapter(self.auth)
        self.pingjia = pingjia or PingjiaAdapter(self.auth)
        self.sjjx = sjjx or SjjxAdapter(self.auth)
        self.art = art or ArtAdapter(self.auth)
        self._dispatch: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
            "njfu_status": self._tool_status,
            "njfu_login_begin": self._tool_login_begin,
            "njfu_login_verify": self._tool_login_verify,
            "njfu_refresh_login": self._tool_refresh_login,
            "njfu_jw_calendar": self._tool_jw_calendar,
            "njfu_jw_schedule": self._tool_jw_schedule,
            "njfu_jw_lookup_schedule": self._tool_jw_lookup_schedule,
            "njfu_jw_classrooms": self._tool_jw_classrooms,
            "njfu_jw_grades": self._tool_jw_grades,
            "njfu_jw_gpa": self._tool_jw_gpa,
            "njfu_jw_exams": self._tool_jw_exams,
            "njfu_jw_profile": self._tool_jw_profile,
            "njfu_jw_plan": self._tool_jw_plan,
            "njfu_jw_selection": self._tool_jw_selection,
            "njfu_jw_certificates": self._tool_jw_certificates,
            "njfu_jw_certificate_action": self._tool_jw_certificate_action,
            "njfu_jw_export_ics": self._tool_jw_export_ics,
            "njfu_jw_modules": self._tool_jw_modules,
            "njfu_jw_page": self._tool_jw_page,
            "njfu_ehall_card": self._tool_ehall_card,
            "njfu_ehall_notices": self._tool_ehall_notices,
            "njfu_zhxg_leave_list": self._tool_zhxg_leave_list,
            "njfu_zhxg_leave_detail": self._tool_zhxg_leave_detail,
            "njfu_zhxg_leave_notifications": self._tool_zhxg_leave_notifications,
            "njfu_zhxg_leave_apply": self._tool_zhxg_leave_apply,
            "njfu_zhxg_leave_action": self._tool_zhxg_leave_action,
            "njfu_lib_profile": self._tool_lib_profile,
            "njfu_lib_loans": self._tool_lib_loans,
            "njfu_lib_search": self._tool_lib_search,
            "njfu_lib_book_detail": self._tool_lib_book_detail,
            "njfu_lib_action": self._tool_lib_action,
            "njfu_icard_summary": self._tool_icard_summary,
            "njfu_icard_bills": self._tool_icard_bills,
            "njfu_icard_electricity": self._tool_icard_electricity,
            "njfu_icard_charges": self._tool_icard_charges,
            "njfu_badminton_status": self._tool_badminton_status,
            "njfu_badminton_grid": self._tool_badminton_grid,
            "njfu_badminton_action": self._tool_badminton_action,
            "njfu_bus_schedules": self._tool_bus_schedules,
            "njfu_bus_records": self._tool_bus_records,
            "njfu_bus_action": self._tool_bus_action,
            "njfu_seat_status": self._tool_seat_status,
            "njfu_seat_rooms": self._tool_seat_rooms,
            "njfu_lib_spaces": self._tool_lib_spaces,
            "njfu_teacher_search": self._tool_teacher_search,
            "njfu_xz_badminton_status": self._tool_xz_badminton_status,
            "njfu_xz_badminton_grid": self._tool_xz_badminton_grid,
            "njfu_xz_badminton_action": self._tool_xz_badminton_action,
            "njfu_sjyr_profile": self._tool_sjyr_profile,
            "njfu_sjyr_activities": self._tool_sjyr_activities,
            "njfu_sjyr_register": self._tool_sjyr_register,
            "njfu_repair_records": self._tool_repair_records,
            "njfu_repair_submit": self._tool_repair_submit,
            "njfu_ehall_tasks": self._tool_ehall_tasks,
            "njfu_ehall_schedule": self._tool_ehall_schedule,
            "njfu_ehall_email": self._tool_ehall_email,
            "njfu_chaoxing_query": self._tool_chaoxing_query,
            "njfu_zzdy_query": self._tool_zzdy_query,
            "njfu_pay_query": self._tool_pay_query,
            "njfu_pingjia_list": self._tool_pingjia_list,
            "njfu_pingjia_submit": self._tool_pingjia_submit,
            "njfu_sjjx_query": self._tool_sjjx_query,
            "njfu_art_events": self._tool_art_events,
            "njfu_art_action": self._tool_art_action,
        }

    def list_tools(self) -> list[dict[str, Any]]:
        return TOOLS

    def call(self, name: str, raw_args: Any = None) -> dict[str, Any]:
        tool = TOOL_BY_NAME.get(name)
        if not tool:
            raise InvalidArgumentError(f"未知工具：{name}")
        args = validate_tool_args(tool, {} if raw_args is None else raw_args)
        return self._dispatch[name](args)

    def probe_systems(self) -> dict[str, Any]:
        return self.ehall.probe_systems()

    def reset_sessions(self) -> None:
        """清理所有子系统适配器在内存中缓存的令牌与用户状态（防止切号或重登串号）。"""
        for attr in (
            "jwxt", "ehall", "zhxg", "library", "icard", "badminton", "bus",
            "libseat", "sports", "bmsports", "sjyr", "repair", "chaoxing",
            "zzdy", "pay", "pingjia", "sjjx", "art",
        ):
            adapter = getattr(self, attr, None)
            if adapter is not None and hasattr(adapter, "reset_session"):
                adapter.reset_session()

    def clear_session(self, *, keep_trusted_device: bool = False) -> dict[str, Any]:
        """清理本机 Cookie 会话与全部适配器内存令牌。"""
        self.reset_sessions()
        return self.auth.clear_session(keep_trusted_device=keep_trusted_device)

    def interactive_login(self, *, service: str = JWXT_SERVICE) -> dict[str, Any]:
        self.reset_sessions()
        return self.auth.interactive_login(service=service)

    @staticmethod
    def _resolve_service_url(key: Optional[str]) -> str:
        if key == "ehall":
            return EHALL_SERVICE
        if key == "zhxg":
            return ZHXG_SERVICE
        return JWXT_SERVICE

    def _tool_status(self, args: dict[str, Any]) -> dict[str, Any]:
        out = inspect_local_status(self.paths)
        out.update(
            {
                "source": "local",
                "fetchedAt": utc_local_now_iso(),
                "server": {
                    "name": SERVER_NAME,
                    "version": __version__,
                    "python": platform.python_version(),
                    "platform": f"{platform.system().lower()}-{platform.machine()}",
                },
            }
        )
        if args.get("probe"):
            out["probe"] = self.ehall.probe_systems()
        return out

    def _tool_login_begin(self, args: dict[str, Any]) -> dict[str, Any]:
        self.reset_sessions()
        return self.auth.login_begin(
            student_no=args.get("studentNo"),
            password=args.get("password"),
            service=self._resolve_service_url(args.get("service")),
            send_sms=True if args.get("sendSms") is None else bool(args.get("sendSms")),
        )

    def _tool_login_verify(self, args: dict[str, Any]) -> dict[str, Any]:
        self.reset_sessions()
        return self.auth.login_verify(
            code=str(args["code"]),
            trust_device=True if args.get("trustDevice") is None else bool(args.get("trustDevice")),
        )

    def _tool_refresh_login(self, args: dict[str, Any]) -> dict[str, Any]:
        if args.get("force"):
            self.reset_sessions()
        return self.auth.refresh_login(
            force=bool(args.get("force")),
            service=self._resolve_service_url(args.get("service")),
        )

    def _tool_jw_calendar(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.jwxt.get_calendar(semester=args.get("semester"))

    def _tool_jw_schedule(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.jwxt.get_schedule(
            weeks=args.get("weeks"),
            semester=args.get("semester"),
            fmt=args.get("format") or "text",
        )

    def _tool_jw_lookup_schedule(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.jwxt.lookup_schedule(
            kind=str(args["kind"]),
            query=str(args["query"]),
            semester=args.get("semester"),
            week=args.get("week"),
        )

    def _tool_jw_classrooms(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.jwxt.get_classrooms(
            week=int(args["week"]),
            semester=args.get("semester"),
            campus=args.get("campus") or "",
            match=args.get("match") or "",
            weekday=args.get("weekday"),
            slot=args.get("slot"),
        )

    def _tool_jw_grades(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.jwxt.get_grades(
            kind=args.get("kind") or "course",
            semester=args.get("semester") or "",
            course=args.get("course") or "",
            display_mode=args.get("displayMode") or "all",
            only_failed=bool(args.get("onlyFailed")),
            include_makeup=bool(args.get("includeMakeup")),
        )

    def _tool_jw_gpa(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.jwxt.get_gpa_analysis(
            semester=args.get("semester") or "",
            course_attrs=args.get("courseAttrs"),
            course_natures=args.get("courseNatures"),
            exclude_pe=bool(args.get("excludePE")),
            exclude_practice=bool(args.get("excludePractice")),
            display_mode=args.get("displayMode") or "max",
            include_makeup=bool(args.get("includeMakeup")),
            include_courses=bool(args.get("includeCourses")),
        )

    def _tool_jw_exams(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.jwxt.get_exams(
            kind=args.get("kind") or "schedule",
            semester=args.get("semester"),
            exam_name=args.get("examName") or "",
            term_type=args.get("termType") or "",
        )

    def _tool_jw_profile(self, _args: dict[str, Any]) -> dict[str, Any]:
        return self.jwxt.get_profile()

    def _tool_jw_plan(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.jwxt.get_plan(
            kind=args.get("kind") or "execution",
            semester=args.get("semester"),
            years=int(args.get("years") or 4),
            start_year=args.get("startYear"),
            detail=bool(args.get("detail")),
            grade=args.get("grade") or "",
            college=args.get("college") or "",
            major=args.get("major") or "",
            major_id=args.get("majorId") or "",
        )

    def _tool_jw_selection(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.jwxt.get_selection(kind=args.get("kind") or "result", semester=args.get("semester"))

    def _tool_jw_certificates(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.jwxt.get_certificates(mode=args.get("mode") or "history")

    def _tool_jw_certificate_action(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.jwxt.certificate_action(
            action=str(args["action"]),
            manage_id=args.get("manageId") or "",
            cert_type=args.get("certType") or "",
            generation_id=args.get("generationId") or "",
            save_dir=args.get("saveDir") or "",
            save_path=args.get("savePath") or "",
            dry_run=args.get("dryRun"),
        )

    def _tool_jw_export_ics(self, args: dict[str, Any]) -> dict[str, Any]:
        kind = args.get("kind") or "courses"
        sem = args.get("semester")
        # 仅导出考试时不额外拉教学周历，减少一次 HTTP 请求
        cal = self.jwxt.get_calendar(semester=sem) if kind in ("courses", "all") else None
        cal_sem = str((cal or {}).get("semester") or "").strip()
        query_sem = sem or (cal_sem if re.match(SEMESTER_RE, cal_sem) else None)
        sched = self.jwxt.get_schedule(semester=query_sem, fmt="json") if kind in ("courses", "all") else None
        exams = self.jwxt.get_exams(kind="schedule", semester=query_sem) if kind in ("exams", "all") else None
        out = export_campus_ics(
            calendar_data=cal,
            schedule_data=sched,
            exams_data=exams,
            kind=kind,
            semester=query_sem or cal_sem,
            campus=args.get("campus") or "auto",
            closed_dates=args.get("closedDates"),
            makeup_dates=args.get("makeupDates"),
            alarm_minutes=15 if args.get("alarmMinutes") is None else int(args["alarmMinutes"]),
            save_dir=args.get("saveDir") or "",
            save_path=args.get("savePath") or "",
        )
        return {"ok": True, "source": "jwxt", "fetchedAt": utc_local_now_iso(), **out}

    def _tool_jw_modules(self, _args: dict[str, Any]) -> dict[str, Any]:
        return self.jwxt.get_modules()

    def _tool_jw_page(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.jwxt.fetch_readonly_page(path=str(args["path"]))

    def _tool_ehall_card(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.ehall.get_card_balance(include_summary=bool(args.get("includeSummary")))

    def _tool_ehall_notices(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.ehall.get_notices(
            scope=args.get("scope") or "dept",
            site=args.get("site") or "",
            column=args.get("column") or "",
            limit=int(args.get("limit") or 10),
        )

    def _tool_zhxg_leave_list(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.zhxg.list_leaves(
            status=args.get("status") or "all",
            page=int(args.get("page") or 1),
            page_size=int(args.get("pageSize") or 20),
            include_notifications=True if args.get("includeNotifications") is None else bool(args.get("includeNotifications")),
        )

    def _tool_zhxg_leave_detail(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.zhxg.get_leave_detail(
            leave_id=str(args["leaveId"]),
            include_report_back=True if args.get("includeReportBack") is None else bool(args.get("includeReportBack")),
            include_notifications=True if args.get("includeNotifications") is None else bool(args.get("includeNotifications")),
        )

    def _tool_zhxg_leave_notifications(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.zhxg.get_leave_notifications(
            limit=int(args.get("limit") or 20),
            only_unread=bool(args.get("onlyUnread")),
            leave_id=args.get("leaveId") or "",
            notification_id=args.get("notificationId") or "",
        )

    def _tool_zhxg_leave_apply(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.zhxg.apply_leave(
            start_time=str(args["startTime"]),
            end_time=str(args["endTime"]),
            reason=str(args["reason"]),
            destination=str(args["destination"]),
            category=args.get("category") or "事假",
            phone=args.get("phone") or "",
            parent_notified=True if args.get("parentNotified") is None else bool(args.get("parentNotified")),
            leave_type_code=args.get("leaveTypeCode") or "",
            extend_leave_id=args.get("extendLeaveId") or "",
            save_draft=bool(args.get("saveDraft")),
            dry_run=True if args.get("dryRun") is None else bool(args.get("dryRun")),
        )

    def _tool_zhxg_leave_action(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.zhxg.leave_action(
            action=str(args["action"]),
            leave_id=str(args["leaveId"]),
            report_back_id=args.get("reportBackId") or "",
            return_time=args.get("returnTime") or "",
            save_draft=bool(args.get("saveDraft")),
            dry_run=True if args.get("dryRun") is None else bool(args.get("dryRun")),
        )

    def _tool_lib_profile(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.library.get_profile(
            include_rules=True if args.get("includeRules") is None else bool(args.get("includeRules")),
            include_messages=True if args.get("includeMessages") is None else bool(args.get("includeMessages")),
        )

    def _tool_lib_loans(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.library.get_loans(
            kind=args.get("kind") or "current",
            page=int(args.get("page") or 1),
            limit=int(args.get("limit") or 20),
        )

    def _tool_lib_search(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.library.search_books(
            mode=args.get("mode") or "search",
            query=args.get("query") or "",
            field=args.get("field") or "keyword",
            only_on_shelf=bool(args.get("onlyOnShelf")),
            sort_by=args.get("sortBy") or "relevance",
            page=int(args.get("page") or 1),
            limit=int(args.get("limit") or 10),
        )

    def _tool_lib_book_detail(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.library.get_book_detail(
            record_id=int(args["recordId"]),
            holdings_limit=int(args.get("holdingsLimit") or 50),
        )

    def _tool_lib_action(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.library.library_action(
            action=str(args["action"]),
            loan_ids=[int(x) for x in args["loanIds"]] if args.get("loanIds") is not None else None,
            request_id=int(args["requestId"]) if args.get("requestId") is not None else None,
            dry_run=True if args.get("dryRun") is None else bool(args.get("dryRun")),
        )

    def _tool_icard_summary(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.icard.get_summary(
            date_from=args.get("dateFrom") or "",
            date_to=args.get("dateTo") or "",
        )

    def _tool_icard_bills(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.icard.get_bills(
            date_from=args.get("dateFrom") or "",
            date_to=args.get("dateTo") or "",
            bill_type=args.get("type") or "all",
            page=int(args.get("page") or 1),
            limit=int(args.get("limit") or 20),
        )

    def _tool_icard_electricity(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.icard.get_electricity(
            campus=args.get("campus") or "",
            group=args.get("group") or "",
            feeitem_id=args.get("feeitemId") or "",
            building=args.get("building") or "",
            room=args.get("room") or "",
            meter=args.get("meter") or "all",
        )

    def _tool_icard_charges(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.icard.get_charges(
            page=int(args.get("page") or 1),
            limit=int(args.get("limit") or 20),
            include_items=bool(args.get("includeItems")),
            shower_phone=args.get("showerPhone") or "",
        )

    def _tool_badminton_status(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.badminton.get_status(
            page=int(args.get("page") or 1),
            limit=int(args.get("limit") or 20),
        )

    def _tool_badminton_grid(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.badminton.get_grid(
            date=args.get("date") or "",
            court_id=int(args["courtId"]) if args.get("courtId") is not None else None,
            only_available=bool(args.get("onlyAvailable")),
            student_only=True if args.get("studentOnly") is None else bool(args.get("studentOnly")),
        )

    def _tool_badminton_action(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.badminton.booking_action(
            action=str(args["action"]),
            court_id=int(args["courtId"]) if args.get("courtId") is not None else None,
            date=args.get("date") or "",
            slots=args.get("slots"),
            booking_id=int(args["bookingId"]) if args.get("bookingId") is not None else None,
            waitlist_id=int(args["waitlistId"]) if args.get("waitlistId") is not None else None,
            dry_run=True if args.get("dryRun") is None else bool(args.get("dryRun")),
        )

    def _tool_bus_schedules(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.bus.get_schedules(
            mode=args.get("mode") or "regular",
            date=args.get("date") or "",
            direction=args.get("direction") or "",
        )

    def _tool_bus_records(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.bus.get_records(
            scope=args.get("scope") or "all",
            page=int(args.get("page") or 1),
            limit=int(args.get("limit") or 20),
            instance_id=args.get("instanceId") or "",
        )

    def _tool_bus_action(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.bus.bus_action(
            action=str(args["action"]),
            date=args.get("date") or "",
            direction=args.get("direction") or "",
            departure_time=args.get("departureTime") or "",
            phone=args.get("phone") or "",
            seat_no=args.get("seatNo") or "",
            reason=args.get("reason") or "",
            feedback=args.get("feedback") or "",
            record_id=args.get("recordId") or "",
            mode=args.get("mode") or "regular",
            dry_run=True if args.get("dryRun") is None else bool(args.get("dryRun")),
        )

    def _tool_seat_status(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.libseat.get_status(
            date_from=args.get("dateFrom") or "",
            date_to=args.get("dateTo") or "",
            include_stats=True if args.get("includeStats") is None else bool(args.get("includeStats")),
            deduct_temp_leave=bool(args.get("deductTempLeave")),
            page=int(args.get("page") or 1),
            limit=int(args.get("limit") or 50),
        )

    def _tool_seat_rooms(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.libseat.get_rooms(
            floor=args.get("floor") or "",
            room_name=args.get("roomName") or "",
            date=args.get("date") or "",
            start_time=args.get("startTime") or "",
            end_time=args.get("endTime") or "",
            seat_name=args.get("seatName") or "",
            preference=args.get("preference") or "",
            only_available=bool(args.get("onlyAvailable")),
            limit=int(args.get("limit") or 40),
        )

    def _tool_lib_spaces(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.libseat.get_spaces(
            kind=args.get("kind") or "study_room",
            date=args.get("date") or "",
            keyword=args.get("keyword") or "",
            start_time=args.get("startTime") or "",
            end_time=args.get("endTime") or "",
            only_available=bool(args.get("onlyAvailable")),
        )

    def _tool_teacher_search(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.teacher.search_teachers(
            name=args.get("name") or "",
            department=args.get("department") or "",
            discipline=args.get("discipline") or "",
            title=args.get("title") or "",
            profile_url=args.get("profileUrl") or "",
            page=int(args.get("page") or 1),
            limit=int(args.get("limit") or 16),
        )

    def _sports_adapter(self, campus: Optional[str]) -> SportsAdapter:
        return self.bmsports if campus == "baima" else self.sports

    def _tool_xz_badminton_status(self, args: dict[str, Any]) -> dict[str, Any]:
        return self._sports_adapter(args.get("campus")).get_status()

    def _tool_xz_badminton_grid(self, args: dict[str, Any]) -> dict[str, Any]:
        return self._sports_adapter(args.get("campus")).get_grid(
            date=args.get("date") or "",
            venue=args.get("venue") or "",
            only_available=bool(args.get("onlyAvailable")),
        )

    def _tool_xz_badminton_action(self, args: dict[str, Any]) -> dict[str, Any]:
        return self._sports_adapter(args.get("campus")).sports_action(
            action=str(args["action"]),
            date=args.get("date") or "",
            start_time=args.get("startTime") or "",
            court_no=args.get("courtNo") or "",
            reservation_id=args.get("reservationId") or "",
            dry_run=True if args.get("dryRun") is None else bool(args.get("dryRun")),
        )

    def _tool_sjyr_profile(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.sjyr.get_profile(include_rules=bool(args.get("includeRules")))

    def _tool_sjyr_activities(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.sjyr.get_activities(
            scope=args.get("scope") or "all",
            keyword=args.get("keyword") or "",
            category=args.get("category") or "",
            campus=args.get("campus") or "",
            status=args.get("status") or "",
            activity_id=args.get("activityId") or "",
            page=int(args.get("page") or 1),
            limit=int(args.get("limit") or 12),
        )

    def _tool_sjyr_register(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.sjyr.register_activity(
            activity_id=str(args["activityId"]),
            form_data=args.get("formData"),
            dry_run=True if args.get("dryRun") is None else bool(args.get("dryRun")),
        )

    def _tool_repair_records(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.repair.get_repair_records(
            scope=args.get("scope") or "all",
            page=int(args.get("page") or 1),
            limit=int(args.get("limit") or 20),
            instance_id=args.get("instanceId") or "",
        )

    def _tool_repair_submit(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.repair.submit_repair(
            location=str(args["location"]),
            description=str(args["description"]),
            phone=args.get("phone") or "",
            image_path=args.get("imagePath") or "",
            dry_run=True if args.get("dryRun") is None else bool(args.get("dryRun")),
        )

    def _tool_ehall_tasks(self, args: dict[str, Any]) -> dict[str, Any]:
        page = int(args.get("page") or 1)
        limit = int(args.get("limit") or 20)
        res = self.ehall.get_tasks(scope=args.get("scope") or "all", page=page, limit=limit)
        if True if args.get("includeApaas") is None else bool(args.get("includeApaas")):
            try:
                res["apaasWorkflow"] = self.repair.get_global_workflow_tasks(page=page, limit=limit)
            except Exception as e:
                res["apaasWorkflowError"] = str(e)
        return res

    def _tool_ehall_schedule(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.ehall.get_schedule(
            start_date=args.get("startDate") or "",
            end_date=args.get("endDate") or "",
            include_categories=True if args.get("includeCategories") is None else bool(args.get("includeCategories")),
            include_ics=bool(args.get("includeIcs")),
        )

    def _tool_ehall_email(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.ehall.get_email(limit=int(args.get("limit") or 20))

    def _tool_chaoxing_query(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.chaoxing.query(
            scope=args.get("scope") or "courses",
            course_name=args.get("courseName") or "",
            course_id=args.get("courseId") or "",
            include_ended=bool(args.get("includeEnded")),
            only_pending=bool(args.get("onlyPending")),
            limit=int(args.get("limit") or 20),
        )

    def _tool_zzdy_query(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.zzdy.query(
            scope=args.get("scope") or "all",
            page=int(args.get("page") or 1),
            limit=int(args.get("limit") or 20),
        )

    def _tool_pay_query(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.pay.query(
            scope=args.get("scope") or "all",
            bill_no=args.get("billNo") or "",
        )

    def _tool_pingjia_list(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.pingjia.list_evaluations(
            scope=args.get("scope") or "courses",
            task_id=args.get("taskId") or "",
            semester=args.get("semester") or "",
            course_eval_id=args.get("courseEvalId") or "",
            only_pending=bool(args.get("onlyPending")),
        )

    def _tool_pingjia_submit(self, args: dict[str, Any]) -> dict[str, Any]:
        ts_raw = args.get("targetScore")
        ts_val = float(ts_raw) if ts_raw is not None else None
        return self.pingjia.submit_evaluation(
            action=args.get("action") or "evaluate_course",
            task_id=args.get("taskId") or "",
            semester=args.get("semester") or "",
            course_eval_id=args.get("courseEvalId") or "",
            course_name=args.get("courseName") or "",
            scores=args.get("scores"),
            preset=args.get("preset") or "excellent",
            target_score=ts_val,
            comment=args.get("comment") or "",
            item_choices=args.get("itemChoices"),
            avoid_identical=True if args.get("avoidIdentical") is None else bool(args.get("avoidIdentical")),
            dry_run=True if args.get("dryRun") is None else bool(args.get("dryRun")),
        )

    def _tool_sjjx_query(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.sjjx.query(
            scope=args.get("scope") or "overview",
            section=args.get("section") or "notices",
            limit=int(args.get("limit") or 20),
        )

    def _tool_art_events(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.art.query_events(
            event_id=int(args["eventId"]) if args.get("eventId") is not None else 0,
            page=int(args.get("page") or 1),
            limit=int(args.get("limit") or 20),
            only_bookable=bool(args.get("onlyBookable")),
        )

    def _tool_art_action(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.art.seat_action(
            action=str(args["action"]),
            event_id=int(args["eventId"]),
            seat_ids=[int(x) for x in args["seatIds"]] if args.get("seatIds") is not None else None,
            dry_run=True if args.get("dryRun") is None else bool(args.get("dryRun")),
        )
