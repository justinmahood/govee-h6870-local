"""Priority lease arbiter for real-time lighting frame sources.

Decouples input bridges (Sendspin, WLED AudioSync V2, DDP/Art-Net, or custom
external sources) so no bridge needs to inspect or reference another bridge.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import time
from typing import TYPE_CHECKING, Callable, Literal, Mapping

if TYPE_CHECKING:
    from .animations import EffectStyle
    from .sources import PlaybackSource

SYNC_POLICIES: dict[str, dict[str, int]] = {
    "off": {},
    "sendspin_targets": {"sendspin_targets": 20},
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
_AUTOMATIC_INPUTS = frozenset().union(*SYNC_POLICIES.values())


@dataclass(frozen=True)
class FrameSource:
    """The policy key is independent of the session that owns and releases a lease."""

    kind: str
    session_id: str
    display_id: str | None = None
    override: Literal["speech", "designer", "mapper", "stream"] | None = None
    controller: Literal["direct", "live_sync", "destination"] = "direct"
    target_id: str | None = None
    playback: PlaybackSource | None = None
    # A style change on the same direct stream does not change ownership.
    direct_style: EffectStyle | None = field(default=None, compare=False)
    cancelled: Callable[[], bool] | None = field(default=None, compare=False, repr=False)

    @classmethod
    def music(cls, source: str, display_id: str | None = None, *, speech: bool = False) -> FrameSource:
        kind = "wled_audiosync" if source == "wled" else source
        session = f"music:{display_id}:{kind}" if display_id else kind
        return cls(kind, session, display_id, "speech" if speech else None)

    def priority_for(self, policy: Mapping[str, int]) -> int | None:
        if self.override == "speech":
            return 32 if self.display_id is None else 31
        if self.override is not None:
            return {"mapper": 40, "designer": 30, "stream": 5}[self.override]
        if self.controller in ("live_sync", "destination") and self.kind == "sendspin":
            base = policy.get("sendspin_targets", policy.get("sendspin"))
            # A selected destination outranks an armed effect on the same feed.
            return None if base is None else base + (3 if self.controller == "destination" else 2)
        if self.kind not in policy or self.kind == "sendspin_targets":
            return None
        # Prefer unified rendering of the same input without crossing the next
        # transport's priority (in particular, AudioSync must still yield to DDP).
        return policy[self.kind] + int(self.display_id is not None)


@dataclass
class SourceLease:
    """An active real-time frame lease held by an input bridge."""

    source_id: str
    priority: int
    expires_at: float
    allow_when_off: bool = False
    request: FrameSource | None = None
    lease_id: int = 0


class FrameArbiter:
    """Arbitrates competing real-time frame sources via priority + TTL leases."""

    def __init__(self, policy: Mapping[str, int] | None = None) -> None:
        self._policy: dict[str, int] = dict(policy) if policy is not None else dict(SYNC_POLICIES["sendspin"])
        self._leases: dict[str, SourceLease] = {}
        self._last_lease_id = 0

    @property
    def policy(self) -> dict[str, int]:
        return dict(self._policy)

    def _prune(self, now: float) -> None:
        expired = [sid for sid, lease in self._leases.items() if lease.expires_at <= now]
        for sid in expired:
            del self._leases[sid]

    def _winner(self, now: float | None) -> SourceLease | None:
        self._prune(time.monotonic() if now is None else now)
        if not self._leases:
            return None
        return max(self._leases.values(), key=lambda l: l.priority)

    def active_source(self, now: float | None = None) -> str | None:
        """Return the currently winning non-expired source_id, or None."""
        winner = self._winner(now)
        return winner.source_id if winner else None

    def request_for(self, owner: str | None) -> FrameSource | None:
        """Read the delivered owner's request without pruning leases from a snapshot."""
        lease = self._leases.get(owner) if owner is not None else None
        return lease.request if lease else None

    def active_lease_id(self, source_id: str, now: float | None = None) -> int | None:
        """Identify a continuous winning lease even if a later stream reuses its name."""
        winner = self._winner(now)
        return winner.lease_id if winner and winner.source_id == source_id else None

    def set_policy(self, policy: Mapping[str, int], now: float | None = None) -> bool:
        """Replace the allowed-source priority table.

        Returns True if the previously winning active source was revoked.
        """
        t = time.monotonic() if now is None else now
        self._prune(t)
        prev_winner = self.active_source(t)
        self._policy = dict(policy)
        for sid, lease in list(self._leases.items()):
            if lease.allow_when_off:
                continue
            priority = lease.request.priority_for(self._policy) if lease.request else self._policy.get(sid)
            if priority is None:
                del self._leases[sid]
            else:
                lease.priority = priority
        new_winner = self.active_source(t)
        return prev_winner is not None and prev_winner != new_winner

    def _candidate(
        self,
        source: str | FrameSource,
        now: float,
        custom_priority: int | None,
        allow_when_off: bool,
    ) -> SourceLease | None:
        self._prune(now)
        request = source if isinstance(source, FrameSource) else FrameSource(source, source)
        priority = request.priority_for(self._policy)
        # External bridges can supply a priority. Built-in inputs still require
        # an eligible transport or an explicit override.
        if custom_priority is not None and request.display_id is None and request.override is None:
            external = request.kind not in _AUTOMATIC_INPUTS
            if priority is not None or allow_when_off or (external and self._policy):
                priority = int(custom_priority)
        if priority is None or any(
            sid != request.session_id and lease.priority >= priority for sid, lease in self._leases.items()
        ):
            return None
        return SourceLease(request.session_id, priority, now, allow_when_off, request)

    def can_accept(
        self,
        source_id: str | FrameSource,
        *,
        now: float | None = None,
        custom_priority: int | None = None,
        allow_when_off: bool = False,
    ) -> bool:
        """Check eligibility without changing ownership."""
        t = time.monotonic() if now is None else now
        return self._candidate(source_id, t, custom_priority, allow_when_off) is not None

    def try_acquire(
        self,
        source_id: str | FrameSource,
        *,
        ttl_s: float = 2.5,
        now: float | None = None,
        custom_priority: int | None = None,
        allow_when_off: bool = False,
    ) -> bool:
        """Acquire or refresh a permitted lease unless an equal or higher priority wins."""
        t = time.monotonic() if now is None else now
        lease = self._candidate(source_id, t, custom_priority, allow_when_off)
        if lease is None:
            return False
        lease.expires_at = t + max(0.1, float(ttl_s))
        existing = self._leases.get(lease.source_id)
        if existing is None:
            self._last_lease_id += 1
            lease.lease_id = self._last_lease_id
        else:
            lease.lease_id = existing.lease_id
        self._leases[lease.source_id] = lease
        return True

    @staticmethod
    def _session(source: str | FrameSource) -> str:
        return source.session_id if isinstance(source, FrameSource) else source

    def holds_speech(self, session_id: str | FrameSource, now: float | None = None) -> bool:
        self._prune(time.monotonic() if now is None else now)
        lease = self._leases.get(self._session(session_id))
        return bool(lease and lease.request and lease.request.override == "speech")

    def downgrade_speech(self, music: FrameSource, now: float | None = None) -> bool:
        """Drop the override without extending the current transport lease."""
        t = time.monotonic() if now is None else now
        if music.override or not self.holds_speech(music, t):
            return False
        candidate = self._candidate(music, t, None, False)
        if candidate is None:
            return False
        existing = self._leases[music.session_id]
        candidate.expires_at = existing.expires_at
        candidate.lease_id = existing.lease_id
        self._leases[music.session_id] = candidate
        return True

    def has_lease(self, session_id: str | FrameSource, now: float | None = None) -> bool:
        """Include sessions temporarily preempted by a higher-priority source."""
        self._prune(time.monotonic() if now is None else now)
        return self._session(session_id) in self._leases

    def release(self, source_id: str | FrameSource, now: float | None = None) -> bool:
        """Return whether removing the winner leaves no active lease."""
        t = time.monotonic() if now is None else now
        session = self._session(source_id)
        prev_winner = self.active_source(t)
        self._leases.pop(session, None)
        return prev_winner == session and self.active_source(t) is None

    def clear(self) -> None:
        self._leases.clear()
