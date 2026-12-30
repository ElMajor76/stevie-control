"""Shared source-switch and LE Audio transition state (zero GTK/Qt dependencies)."""

from __future__ import annotations

SOURCE_SWITCH_TIMEOUT_S = 12.0
SOURCE_SWITCH_POLL_MS = 1000
LE_AUDIO_REREAD_MS: tuple[int, ...] = (500, 1500, 3500)
LE_AUDIO_FINAL_CHECK_MS = 4200

REMOTE_SOURCE_MAP: dict[str, str] = {
    "PHONO": "PHONO",
    "BT": "BLUETOOTH",
    "AUDIO_IN": "AUDIO_IN",
    "AURACAST": "AURA",
}


class SourceSwitch:
    """Tracks an in-flight audio source change without timers or toolkit imports.

    The turntable answers SET source with an ACK `(7, 1, 98)` well before the switch
    finishes (especially `AURA`, which can take >3.7 s and occasionally >8 s). Only a
    real confirmation `(7, 1, 34)` / `(7, 1, 82)` or a `sys2` block reporting the target
    source ends the wait; `sys2` blocks still showing the old source are ignored while
    pending so the UI never flickers backwards.
    """

    def __init__(self, initial: str = "PHONO", timeout_s: float = SOURCE_SWITCH_TIMEOUT_S) -> None:
        self.confirmed: str = initial
        self.target: str | None = None
        self.started_at: float | None = None
        self.timeout_s: float = timeout_s

    @property
    def pending(self) -> bool:
        return self.target is not None

    @property
    def displayed(self) -> str:
        return self.target if self.target is not None else self.confirmed

    def request(self, target: str, now: float) -> bool:
        """Start a switch to `target`; returns False if another switch is already pending."""
        if self.pending:
            return False
        self.target = target
        self.started_at = now
        return True

    def on_reported_source(self, src: str, now: float) -> str:
        """Apply a confirmed source from `(7, 1, 34/82)` or `sys2`.

        Returns `"confirmed"`, `"pending"`, or `"updated"`.
        """
        self.confirmed = src
        if self.target is not None:
            if src == self.target:
                self.target = None
                self.started_at = None
                return "confirmed"
            return "pending"
        return "updated"

    def on_event(self, ev: dict, now: float) -> str:
        """Process a decoded protocol event related to source switching."""
        etype = ev.get("type")
        if etype == "source":
            return self.on_reported_source(str(ev["name"]), now)
        if etype == "source_ack":
            return "pending" if self.pending else "ignored"
        if etype == "source_error":
            self.target = None
            self.started_at = None
            return "error"
        return "ignored"

    def expired(self, now: float) -> bool:
        return self.started_at is not None and (now - self.started_at) >= self.timeout_s

    def finish_timeout(self, now: float) -> bool:
        """Clear pending state when expired; returns True if a timeout just completed."""
        if not self.pending or not self.expired(now):
            return False
        self.target = None
        self.started_at = None
        return True

    def cancel(self) -> None:
        self.target = None
        self.started_at = None


class LeAudioSwitch:
    """Tracks a pending LE Audio toggle until `(7, 3, 33/81)` or `sys2` confirms it."""

    def __init__(self, initial: bool = False) -> None:
        self.confirmed: bool = initial
        self.target: bool | None = None

    @property
    def pending(self) -> bool:
        return self.target is not None

    @property
    def displayed(self) -> bool:
        return self.target if self.target is not None else self.confirmed

    def request(self, target: bool) -> None:
        self.target = bool(target)

    def on_state(self, enabled: bool) -> str:
        """Apply a real LE Audio state (never `(7, 3, 97)` ACK)."""
        enabled = bool(enabled)
        self.confirmed = enabled
        if self.target is not None:
            if enabled == self.target:
                self.target = None
                return "confirmed"
            return "pending"
        return "updated"

    def finish_timeout(self) -> bool:
        if self.target is None:
            return False
        self.target = None
        return True

    def cancel(self) -> None:
        self.target = None
