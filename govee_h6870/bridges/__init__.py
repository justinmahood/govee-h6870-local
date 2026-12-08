"""External real-time input bridges (DDP/Art-Net and Music Assistant Sendspin)."""

from .ddp import DdpArtnetReceiver
from .sendspin import RENDER_FPS, SendspinVisualizerBridge

__all__ = ["DdpArtnetReceiver", "RENDER_FPS", "SendspinVisualizerBridge"]
