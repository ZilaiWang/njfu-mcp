"""南京林业大学 MCP 服务与稳定 Python SDK（纯 Python 标准库，零外部依赖）。"""

from __future__ import annotations

import sys as _sys

if _sys.version_info < (3, 8):
    raise RuntimeError(
        f"njfu-mcp 需要 Python 3.8 及以上版本（当前为 {_sys.version.split()[0]}）"
    )

__version__ = "1.3"
SERVER_NAME = "njfu-mcp"
SERVER_TITLE = "南京林业大学 MCP"

from .adapters.base import CampusAdapter
from .auth import UiaAuthManager
from .config import ConfigPaths, get_paths
from .errors import (
    AuthExpiredError,
    ChallengeRequiredError,
    CircuitOpenError,
    CredentialInvalidError,
    IntranetRequiredError,
    InvalidArgumentError,
    MaintenanceError,
    MissingCredentialError,
    NetworkError,
    NjfuError,
    RateLimitedError,
    SchemaChangedError,
)
from .http_client import HttpResponse, build_opener, fetch_url
from .sdk import NjfuClient
from .server import NjfuMcpServer
from .service import CampusService, TOOLS
from .webvpn import resolve_webvpn_base, rewrite_url_to_webvpn

__all__ = [
    "__version__",
    "SERVER_NAME",
    "SERVER_TITLE",
    "NjfuClient",
    "CampusService",
    "NjfuMcpServer",
    "UiaAuthManager",
    "CampusAdapter",
    "HttpResponse",
    "build_opener",
    "fetch_url",
    "resolve_webvpn_base",
    "rewrite_url_to_webvpn",
    "TOOLS",
    "ConfigPaths",
    "get_paths",
    "NjfuError",
    "MissingCredentialError",
    "CredentialInvalidError",
    "ChallengeRequiredError",
    "AuthExpiredError",
    "CircuitOpenError",
    "RateLimitedError",
    "MaintenanceError",
    "IntranetRequiredError",
    "SchemaChangedError",
    "NetworkError",
    "InvalidArgumentError",
]
