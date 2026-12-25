"""南京林业大学 MCP 服务与稳定 Python SDK（纯 Python 标准库，零外部依赖）。"""

from __future__ import annotations

__version__ = "1.0.0"
SERVER_NAME = "njfu-mcp"
SERVER_TITLE = "南京林业大学 MCP"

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
from .sdk import NjfuClient
from .server import NjfuMcpServer
from .service import CampusService, TOOLS

__all__ = [
    "__version__",
    "SERVER_NAME",
    "SERVER_TITLE",
    "NjfuClient",
    "CampusService",
    "NjfuMcpServer",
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
