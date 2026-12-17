from __future__ import annotations

import subprocess
import sys
import time
from datetime import datetime, timezone
from typing import Any, Callable


def _default_macos_notify(title: str, message: str) -> None:
    """Send a non-blocking macOS desktop notification via osascript."""
    if sys.platform != "darwin":
        return
    safe_title = title.replace("\\", "\\\\").replace('"', '\\"')
    safe_msg = message[:240].replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
    script = f'display notification "{safe_msg}" with title "{safe_title}"'
    try:
        subprocess.Popen(
            ["osascript", "-e", script],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        pass


class AlertManager:
    """Tracks active runtime alerts with per-kind cooldown deduplication and local notification."""

    def __init__(
        self,
        cooldown_seconds: int = 1800,
        notify_fn: Callable[[str, str], None] | None = None,
        clock_fn: Callable[[], float] | None = None,
    ) -> None:
        self.cooldown_seconds = cooldown_seconds
        self._notify_fn = notify_fn or _default_macos_notify
        self._clock_fn = clock_fn or time.monotonic
        self._alerts: dict[str, dict[str, Any]] = {}
        self._last_notified_ts: dict[str, float] = {}
        self._last_resolved: dict[str, Any] | None = None

    @staticmethod
    def _utc_iso() -> str:
        return datetime.now(timezone.utc).isoformat()

    def trigger(self, kind: str, message: str) -> bool:
        """Record an active alert for `kind` and notify if its cooldown has elapsed."""
        now_ts = self._clock_fn()
        now_iso = self._utc_iso()
        prev = self._alerts.get(kind)
        was_same_active = bool(prev and prev.get("active"))

        state: dict[str, Any] = {
            "active": True,
            "kind": kind,
            "message": message,
            "first_seen_at": prev["first_seen_at"] if was_same_active else now_iso,
            "last_seen_at": now_iso,
            "last_notified_at": prev.get("last_notified_at") if was_same_active else None,
            "resolved_at": None,
            "count": (int(prev.get("count", 0)) + 1) if was_same_active else 1,
        }
        self._alerts[kind] = state

        last_ts = self._last_notified_ts.get(kind)
        should_notify = (
            last_ts is None
            or not was_same_active
            or (now_ts - last_ts) >= self.cooldown_seconds
        )
        if should_notify:
            self._last_notified_ts[kind] = now_ts
            state["last_notified_at"] = now_iso
            self._notify_fn(f"xBrain Alert ({kind})", message)
            return True
        return False

    def resolve(self, kind: str, message: str = "Recovered") -> bool:
        """Clear an active alert of `kind` and emit a recovery notification."""
        prev = self._alerts.get(kind)
        if not prev or not prev.get("active"):
            return False
        now_iso = self._utc_iso()
        resolved_state = {
            **prev,
            "active": False,
            "resolved_at": now_iso,
            "resolution_message": message,
        }
        self._alerts.pop(kind, None)
        self._last_notified_ts.pop(kind, None)
        self._last_resolved = resolved_state
        self._notify_fn(f"xBrain Recovered ({kind})", message)
        return True

    def status(self) -> dict[str, Any]:
        """Return a backwards-compatible snapshot of active alerts."""
        active_list = [dict(v) for v in self._alerts.values() if v.get("active")]
        if not active_list:
            base = dict(self._last_resolved) if self._last_resolved else {"active": False}
            base["active"] = False
            base["active_alerts"] = []
            return base
        # Prioritize llm_all_failed as primary alert, else most recently seen
        primary = next((a for a in active_list if a.get("kind") == "llm_all_failed"), None)
        if primary is None:
            primary = max(active_list, key=lambda a: str(a.get("last_seen_at") or ""))
        snap = dict(primary)
        snap["active_alerts"] = active_list
        return snap
