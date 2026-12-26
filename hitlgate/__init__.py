"""Self-hosted human approvals for Python, CLI and CI jobs.

Single-bot settings and named profiles share the same approval engine.
"""

from __future__ import annotations

from .channels.base import (
    Capabilities,
    Channel,
    ChannelError,
    DeliveryUncertain,
    InteractiveChannel,
    PressResult,
)
from .channels.fake import FakeChannel, FakeTransport
from .channels.slack import SlackChannel
from .channels.telegram import BotApi, TelegramChannel
from .config import ConfigError, Settings, load_env_file
from .core.models import Decision, Kind, Option, Request, Status
from .core.update import UpdateResult
from .decorators import ApprovalDenied, require_approval
from .doctor import DoctorReport, doctor
from .setup import setup
from .registry import BotRegistry
from .gateway import Gateway
from .sdk.client import AsyncClient, Client
from .stores import MemoryStore, SQLiteStore, open_store
from .update import handle_update

__version__ = "0.4.0"

__all__ = [
    "ApprovalDenied",
    "AsyncClient",
    "BotApi",
    "BotRegistry",
    "Capabilities",
    "Channel",
    "ChannelError",
    "DeliveryUncertain",
    "Client",
    "ConfigError",
    "Decision",
    "DoctorReport",
    "doctor",
    "setup",
    "FakeChannel",
    "FakeTransport",
    "Gateway",
    "InteractiveChannel",
    "Kind",
    "MemoryStore",
    "Option",
    "PressResult",
    "Request",
    "SQLiteStore",
    "Settings",
    "Status",
    "SlackChannel",
    "TelegramChannel",
    "UpdateResult",
    "__version__",
    "handle_update",
    "load_env_file",
    "open_store",
    "require_approval",
]
