"""Priority lease arbiter for real-time lighting frame sources.

Decouples input bridges (Sendspin, WLED AudioSync V2, DDP/Art-Net, or custom
external sources) so no bridge needs to inspect or reference another bridge.
"""

from __future__ import annotations

from dataclasses import dataclass
import time
from typing import Mapping

SYNC_POLICIES: dict[str, dict[str, int]] = {
    "off": {},
    "sendspin": {
        "sendspin": 20,
        "ddp": 12,
        "wled_audiosync": 10,
    },
    "wled_ddp": {
        "ddp": 15,
        "wled_audiosync": 10,
    },
}


@dataclass
class SourceLease:
    """An active real-time frame lease held by an input bridge."""

    source_id: str
    priority: int
    expires_at: float
    allow_when_off: bool = False


class FrameArbiter:
    """Arbitrates competing real-time frame sources via priority + TTL leases."""

    def __init__(self, policy: Mapping[str, int] | None = None) -> None:
        self._policy: dict[str, int] = dict(policy) if policy is not None else dict(SYNC_POLICIES["sendspin"])
        self._leases: dict[str, SourceLease] = {}

    @property
    def policy(self) -> dict[str, int]:
        return dict(self._policy)

    def _prune(self, now: float) -> None:
        expired = [sid for sid, lease in self._leases.items() if lease.expires_at <= now]
        for sid in expired:
            del self._leases[sid]

    def _winner_locked(self) -> SourceLease | None:
        if not self._leases:
            return None
        return max(self._leases.values(), key=lambda l: l.priority)

    def active_source(self, now: float | None = None) -> str | None:
        """Return the currently winning non-expired source_id, or None."""
        t = time.monotonic() if now is None else now
        self._prune(t)
        winner = self._winner_locked()
        return winner.source_id if winner else None

    def set_policy(self, policy: Mapping[str, int], now: float | None = None) -> bool:
        """Replace the allowed-source priority table.

        Returns True if the previously winning active source was revoked.
        """
        t = time.monotonic() if now is None else now
        self._prune(t)
        prev_winner = self.active_source(t)
        self._policy = dict(policy)
        # Drop any leases not permitted by the new policy and refresh surviving priorities
        for sid in list(self._leases):
            if self._leases[sid].allow_when_off:
                continue
            if sid not in self._policy:
                del self._leases[sid]
            else:
                self._leases[sid].priority = self._policy[sid]
        new_winner = self.active_source(t)
        return prev_winner is not None and prev_winner != new_winner

    def can_accept(
        self,
        source_id: str,
        *,
        now: float | None = None,
        custom_priority: int | None = None,
        allow_when_off: bool = False,
    ) -> bool:
        """Read-only check whether ``source_id`` would win arbitration right now."""
        t = time.monotonic() if now is None else now
        self._prune(t)
        if custom_priority is not None and (source_id in self._policy or len(self._policy) > 0 or allow_when_off):
            prio = int(custom_priority)
        elif source_id in self._policy:
            prio = self._policy[source_id]
        else:
            return False
        return not any(sid != source_id and lease.priority >= prio for sid, lease in self._leases.items())

    def try_acquire(
        self,
        source_id: str,
        *,
        ttl_s: float = 2.5,
        now: float | None = None,
        custom_priority: int | None = None,
        allow_when_off: bool = False,
    ) -> bool:
        """Attempt to acquire or refresh a lease for ``source_id``.

        Returns True iff ``source_id`` is allowed by the current policy and no
        other active lease has equal or higher priority.
        """
        t = time.monotonic() if now is None else now
        self._prune(t)

        if custom_priority is not None and (source_id in self._policy or len(self._policy) > 0 or allow_when_off):
            # Allow explicit priority override (e.g., speech announcement, interactive designer/mapper, or third-party bridge)
            prio = int(custom_priority)
        elif source_id in self._policy:
            prio = self._policy[source_id]
        else:
            return False

        for sid, lease in self._leases.items():
            if sid != source_id and lease.priority >= prio:
                return False

        self._leases[source_id] = SourceLease(
            source_id=source_id,
            priority=prio,
            expires_at=t + max(0.1, float(ttl_s)),
            allow_when_off=allow_when_off,
        )
        return True

    def release(self, source_id: str, now: float | None = None) -> bool:
        """Explicitly release ``source_id``'s lease.

        Returns True if ``source_id`` was the active winner and no other lease
        remains active (signaling the device should restore its prior state).
        """
        t = time.monotonic() if now is None else now
        self._prune(t)
        prev_winner = self.active_source(t)
        self._leases.pop(source_id, None)
        return prev_winner == source_id and self.active_source(t) is None

    def clear(self) -> None:
        self._leases.clear()
