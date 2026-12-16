"""Constants for the Wavefront integration."""

from homeassistant.const import Platform

DOMAIN = "wavefront"
CONF_URL = "url"
DEFAULT_URL = "http://localhost:8099"

PLATFORMS: list[Platform] = [
    Platform.LIGHT,
    Platform.SELECT,
    Platform.NUMBER,
    Platform.SENSOR,
    Platform.BUTTON,
]

SERVICE_PLAY_SCENE = "play_scene"
SERVICE_PLAY_CUSTOM_SCENE = "play_custom_scene"
SERVICE_STOP_EFFECT = "stop_effect"
SERVICE_TAKE_CONTROL = "take_control"
SERVICE_DISCOVER = "discover"
SERVICE_SPEAK = "speak"
