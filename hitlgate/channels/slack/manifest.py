"""The Slack app definition: three bot scopes and no access to messages."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import quote

BOT_SCOPES = ("chat:write", "files:write", "im:write")


def manifest(name: str = "hitlgate") -> dict[str, Any]:
    return {
        "_metadata": {"major_version": 1},
        "display_information": {"name": name, "description": "Asks a human before an automation acts"},
        "features": {"bot_user": {"display_name": name, "always_online": False}},
        "oauth_config": {"scopes": {"bot": list(BOT_SCOPES)}},
        "settings": {
            "interactivity": {"is_enabled": True},
            "org_deploy_enabled": False,
            "socket_mode_enabled": True,
            "token_rotation_enabled": False,
        },
    }


def create_app_url(name: str = "hitlgate") -> str:
    """Slack's own create-app page with the manifest filled in."""
    body = json.dumps(manifest(name), separators=(",", ":"))
    return "https://api.slack.com/apps?new_app=1&manifest_json=" + quote(body, safe="")
