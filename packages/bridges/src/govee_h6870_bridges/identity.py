"""Host-supplied product information for network discovery and announcements."""

from dataclasses import dataclass
import re


DEFAULT_MANUFACTURER = "Wavefront"
DEFAULT_MODEL = "Wavefront Engine"


@dataclass(frozen=True, slots=True, kw_only=True)
class BridgeIdentity:
    """Presentation only. Stored controller and pairing identifiers stay unchanged."""

    name: str
    manufacturer: str
    model: str
    mdns_prefix: str

    def __post_init__(self) -> None:
        for field in ("name", "manufacturer", "model", "mdns_prefix"):
            value = getattr(self, field)
            if not isinstance(value, str):
                raise TypeError(f"{field} must be a string")
            if value != value.strip():
                raise ValueError(f"{field} must not have leading or trailing whitespace")
            if not value or not value.isprintable() or len(value.encode("utf-8")) > 128:
                raise ValueError(f"{field} must be nonblank printable text of at most 128 UTF-8 bytes")
        # The advertised host label appends a hyphen and six MAC digits.
        if not re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,54}[a-zA-Z0-9])?", self.mdns_prefix):
            raise ValueError("mdns_prefix must be a valid host label of up to 56 characters")


def check_identity(identity: BridgeIdentity | None) -> None:
    if identity is not None and not isinstance(identity, BridgeIdentity):
        raise TypeError("Use BridgeIdentity from the same installation as the bridges")
