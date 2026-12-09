"""Push notification helpers (ntfy.sh, Telegram, WhatsApp CallMeBot) and Windows anti-sleep."""

from __future__ import annotations

import ctypes
import json
import os
import urllib.parse
import urllib.request
from dataclasses import dataclass

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001


def set_windows_keep_awake(enable: bool = True) -> bool:
    """Prevent Windows from entering sleep mode while monitoring runs (screen may still turn off)."""
    if os.name != "nt":
        return False
    try:
        flags = (ES_CONTINUOUS | ES_SYSTEM_REQUIRED) if enable else ES_CONTINUOUS
        ctypes.windll.kernel32.SetThreadExecutionState(flags)  # type: ignore[attr-defined]
        return True
    except Exception:  # noqa: BLE001
        return False


@dataclass
class NotifyConfig:
    """Notification destination settings loaded from CLI args or environment variables."""

    ntfy_topic: str | None = None
    tg_token: str | None = None
    tg_chat_id: str | None = None
    wa_phone: str | None = None
    wa_apikey: str | None = None

    @classmethod
    def from_env(cls) -> "NotifyConfig":
        return cls(
            ntfy_topic=os.getenv("NTFY_TOPIC") or None,
            tg_token=os.getenv("TG_BOT_TOKEN") or None,
            tg_chat_id=os.getenv("TG_CHAT_ID") or None,
            wa_phone=os.getenv("WA_PHONE") or None,
            wa_apikey=os.getenv("WA_APIKEY") or None,
        )

    def has_any(self) -> bool:
        return bool(
            self.ntfy_topic
            or (self.tg_token and self.tg_chat_id)
            or (self.wa_phone and self.wa_apikey)
        )


def _http_post(url: str, data: bytes, headers: dict[str, str], timeout: int = 15) -> tuple[bool, str]:
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return (200 <= resp.status < 300, f"HTTP {resp.status}")
    except Exception as exc:  # noqa: BLE001
        return (False, str(exc))


def _http_get(url: str, timeout: int = 15) -> tuple[bool, str]:
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return (200 <= resp.status < 300, f"HTTP {resp.status}")
    except Exception as exc:  # noqa: BLE001
        return (False, str(exc))


def send_ntfy(topic: str, title: str, message: str, urgent: bool = False) -> tuple[bool, str]:
    """Send push notification to phone via ntfy.sh (no account required)."""
    clean_topic = topic.strip().lstrip("/")
    url = f"https://ntfy.sh/{urllib.parse.quote(clean_topic)}"
    headers = {
        "Title": title.encode("ascii", "ignore").decode("ascii") or "Flight Alert",
        "Priority": "urgent" if urgent else "default",
        "Tags": "rotating_light,airplane" if urgent else "airplane",
        "Content-Type": "text/plain; charset=utf-8",
    }
    return _http_post(url, message.encode("utf-8"), headers)


def send_telegram(token: str, chat_id: str, message: str) -> tuple[bool, str]:
    """Send message via Telegram Bot API."""
    url = f"https://api.telegram.org/bot{token.strip()}/sendMessage"
    payload = json.dumps({"chat_id": chat_id.strip(), "text": message}).encode("utf-8")
    return _http_post(url, payload, {"Content-Type": "application/json"})


def send_whatsapp_callmebot(phone: str, apikey: str, message: str) -> tuple[bool, str]:
    """Send WhatsApp message via free CallMeBot gateway."""
    params = urllib.parse.urlencode(
        {"phone": phone.strip(), "text": message, "apikey": apikey.strip()}
    )
    url = f"https://api.callmebot.com/whatsapp.php?{params}"
    return _http_get(url)


def broadcast_alert(
    cfg: NotifyConfig, title: str, message: str, urgent: bool = False
) -> dict[str, str]:
    """Send an alert across all configured channels and return per-channel status."""
    status: dict[str, str] = {}
    full_text = f"{title}\n{message}"

    if cfg.ntfy_topic:
        ok, info = send_ntfy(cfg.ntfy_topic, title, message, urgent=urgent)
        status["ntfy"] = "OK" if ok else f"FAIL ({info})"

    if cfg.tg_token and cfg.tg_chat_id:
        ok, info = send_telegram(cfg.tg_token, cfg.tg_chat_id, full_text)
        status["telegram"] = "OK" if ok else f"FAIL ({info})"

    if cfg.wa_phone and cfg.wa_apikey:
        ok, info = send_whatsapp_callmebot(cfg.wa_phone, cfg.wa_apikey, full_text)
        status["whatsapp"] = "OK" if ok else f"FAIL ({info})"

    return status
