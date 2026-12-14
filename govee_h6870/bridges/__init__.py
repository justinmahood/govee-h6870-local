"""External real-time input bridges (DDP/Art-Net, Music Assistant Sendspin, and WLED shim)."""

from .ddp import DdpArtnetReceiver
from .sendspin import RENDER_FPS, SendspinVisualizerBridge
from .services import BridgeConfig, BridgeServices
from .wled import WledBridge, parse_wled_audiosync_v2

__all__ = [
    "BridgeConfig",
    "BridgeServices",
    "DdpArtnetReceiver",
    "RENDER_FPS",
    "SendspinVisualizerBridge",
    "WledBridge",
    "parse_wled_audiosync_v2",
]
