"""hitlgate — self-hosted human-in-the-loop gateway, Telegram first.

Three doors, one core:
    import hitlgate                      # Python
    hitl ask "..." --timeout 30m         # CLI
    (Phase 2) POST /v1/approvals         # REST

Nothing above the channel layer knows Telegram exists.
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
from .channels.telegram import BotApi, TelegramChannel
from .config import ConfigError, Settings, load_env_file
from .core.models import Decision, Kind, Option, Request, Status
from .core.update import UpdateResult
from .decorators import ApprovalDenied, require_approval
from .doctor import DoctorReport, doctor
from .setup import setup
from .gateway import Gateway
from .sdk.client import AsyncClient, Client
from .stores import MemoryStore, SQLiteStore, open_store
from .update import handle_update

__version__ = "0.2.0"

__all__ = [
    "ApprovalDenied",
    "AsyncClient",
    "BotApi",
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
    "TelegramChannel",
    "UpdateResult",
    "__version__",
    "handle_update",
    "load_env_file",
    "open_store",
    "require_approval",
]
