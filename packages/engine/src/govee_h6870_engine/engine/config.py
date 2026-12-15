"""Flat application settings, CLI compatibility and atomic persistence helpers."""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import json
import logging
import os
from pathlib import Path
import tempfile
from typing import Any, Mapping, Sequence

from .registration import configured_builtins, copy_config
from .runtime_config import RuntimeConfig, default_data_dir

_LOGGER = logging.getLogger(__name__)


def atomic_write_bytes(
    path: Path, content: bytes, *, mode: int | None = None, overwrite: bool = True,
) -> None:
    """Publish complete bytes atomically. With overwrite=False an existing path raises FileExistsError."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_path = Path(fh.name)
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        if mode is not None:
            try:
                tmp_path.chmod(mode)
            except OSError:
                pass
        if overwrite:
            os.replace(tmp_path, path)
        else:
            # A hard link publishes the fully flushed file only if the destination
            # is absent. Opening the final path with "x" would expose partial data.
            os.link(tmp_path, path)
            tmp_path.unlink()
    except BaseException:
        if tmp_path is not None:
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except OSError:
                pass
        raise


def atomic_write_text(
    path: Path, content: str, *, encoding: str = "utf-8", mode: int | None = None, overwrite: bool = True,
) -> None:
    """Publish complete text atomically. With overwrite=False an existing path raises FileExistsError."""
    atomic_write_bytes(path, content.encode(encoding), mode=mode, overwrite=overwrite)


def atomic_write_json(path: Path, data: Any, *, indent: int = 2, overwrite: bool = True) -> None:
    """Atomically serialize JSON to ``path``."""
    atomic_write_text(path, json.dumps(data, indent=indent), encoding="utf-8", overwrite=overwrite)


def _device_entries(raw: Any) -> list[dict[str, Any]]:
    """Preserve incomplete records for driver-specific validation before startup."""
    if raw is None:
        return []
    if not isinstance(raw, (list, tuple)) or any(not isinstance(item, Mapping) for item in raw):
        raise ValueError("Expected a list of device objects")
    return copy_config([dict(item) for item in raw])


def _driver_names(text: str) -> list[str]:
    """Parse the CLI and environment form. Validate names after applying precedence."""
    return [] if text.strip() == "none" else [part.strip() for part in text.split(",")]


def _parse_bool(val: Any, default: bool) -> bool:
    if isinstance(val, bool):
        return val
    if val is None:
        return default
    s = str(val).strip().lower()
    if s in ("1", "true", "yes", "on"):
        return True
    if s in ("0", "false", "no", "off"):
        return False
    return default


@dataclass
class EngineConfig:
    """Combined server, bridge and runtime options for the CLI and existing callers."""

    api_host: str = "0.0.0.0"
    api_port: int = 8099
    ddp_port: int = 4048
    artnet_port: int = 6454
    default_fps: int = RuntimeConfig.default_fps
    max_fps: int = RuntimeConfig.max_fps
    auto_discover: bool = RuntimeConfig.auto_discover

    sendspin_enabled: bool = True
    sendspin_url: str = "ws://localhost:8927/sendspin"
    sendspin_name: str = "Christmas Tree Lights"
    sendspin_latency_ms: int = 0

    wled_enabled: bool = True
    wled_port: int = 80
    wled_mdns: bool = True
    wled_audiosync_port: int = 11988

    data_dir: Path = field(default_factory=default_data_dir)
    devices: list[dict[str, Any]] = field(default_factory=list)
    builtin_drivers: list[str] | None = None

    def runtime_config(self) -> RuntimeConfig:
        """Take a snapshot without HTTP, bridge or pairing settings."""
        return RuntimeConfig(
            default_fps=self.default_fps, max_fps=self.max_fps, auto_discover=self.auto_discover,
            data_dir=self.data_dir, devices=copy_config(self.devices),
            builtin_drivers=self.builtin_drivers,
        )

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable options dict (backwards-compatible with legacy callers)."""
        return {
            "api_host": self.api_host,
            "api_port": self.api_port,
            "ddp_port": self.ddp_port,
            "artnet_port": self.artnet_port,
            "default_fps": self.default_fps,
            "max_fps": self.max_fps,
            "auto_discover": self.auto_discover,
            "sendspin_enabled": self.sendspin_enabled,
            "sendspin_url": self.sendspin_url,
            "sendspin_name": self.sendspin_name,
            "sendspin_latency_ms": self.sendspin_latency_ms,
            "wled_enabled": self.wled_enabled,
            "wled_port": self.wled_port,
            "wled_mdns": self.wled_mdns,
            "wled_audiosync_port": self.wled_audiosync_port,
            "data_dir": str(self.data_dir),
            "devices": copy_config(self.devices),
            **({"builtin_drivers": configured_builtins(self.builtin_drivers)} if self.builtin_drivers is not None else {}),
        }

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any], *, data_dir: Path | None = None) -> EngineConfig:
        """Build an EngineConfig from a plain mapping (e.g., HAOS options.json or test dict)."""
        base = cls()
        merged_devices = _device_entries(raw.get("devices"))
        resolved_dir = data_dir
        if resolved_dir is None:
            raw_dir = raw.get("data_dir")
            resolved_dir = Path(str(raw_dir)) if raw_dir else base.data_dir
        return cls(
            api_host=str(raw.get("api_host", base.api_host)),
            api_port=int(raw.get("api_port", base.api_port)),
            ddp_port=int(raw.get("ddp_port", base.ddp_port)),
            artnet_port=int(raw.get("artnet_port", base.artnet_port)),
            default_fps=int(raw.get("default_fps", base.default_fps)),
            max_fps=int(raw.get("max_fps", base.max_fps)),
            auto_discover=_parse_bool(raw.get("auto_discover"), base.auto_discover),
            sendspin_enabled=_parse_bool(raw.get("sendspin_enabled"), base.sendspin_enabled),
            sendspin_url=str(raw.get("sendspin_url", base.sendspin_url)),
            sendspin_name=str(raw.get("sendspin_name", base.sendspin_name)),
            sendspin_latency_ms=int(raw.get("sendspin_latency_ms", base.sendspin_latency_ms)),
            wled_enabled=_parse_bool(raw.get("wled_enabled"), base.wled_enabled),
            wled_port=int(raw.get("wled_port", base.wled_port)),
            wled_mdns=_parse_bool(raw.get("wled_mdns"), base.wled_mdns),
            wled_audiosync_port=int(raw.get("wled_audiosync_port", base.wled_audiosync_port)),
            data_dir=resolved_dir,
            devices=merged_devices,
            builtin_drivers=configured_builtins(raw["builtin_drivers"]) if "builtin_drivers" in raw else None,
        )

    @classmethod
    def from_sources(
        cls,
        *,
        options_file: Path | str | None = None,
        env: Mapping[str, str] | None = None,
        overrides: Mapping[str, Any] | None = None,
    ) -> EngineConfig:
        """Load config with clean precedence: defaults < JSON options file < env vars < overrides."""
        environ = os.environ if env is None else env
        data: dict[str, Any] = cls().to_dict()

        # 1. Optional JSON config file (e.g., HAOS /data/options.json or --config)
        opt_path = Path(options_file) if options_file is not None else Path(
            environ.get("H6870_OPTIONS_FILE", "/data/options.json")
        )
        if opt_path.is_file():
            try:
                loaded = json.loads(opt_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data.update(loaded)
            except Exception as exc:
                _LOGGER.warning("Failed reading %s: %s", opt_path, exc)

        # 2. Environment variables (H6870_*) override file defaults
        env_map: dict[str, tuple[str, Any]] = {
            "H6870_API_HOST": ("api_host", str),
            "H6870_API_PORT": ("api_port", int),
            "H6870_DDP_PORT": ("ddp_port", int),
            "H6870_ARTNET_PORT": ("artnet_port", int),
            "H6870_DEFAULT_FPS": ("default_fps", int),
            "H6870_MAX_FPS": ("max_fps", int),
            "H6870_AUTO_DISCOVER": ("auto_discover", lambda v: _parse_bool(v, True)),
            "H6870_BUILTIN_DRIVERS": ("builtin_drivers", _driver_names),
            "H6870_SENDSPIN_ENABLED": ("sendspin_enabled", lambda v: _parse_bool(v, True)),
            "H6870_SENDSPIN_URL": ("sendspin_url", str),
            "H6870_SENDSPIN_NAME": ("sendspin_name", str),
            "H6870_SENDSPIN_LATENCY_MS": ("sendspin_latency_ms", int),
            "H6870_WLED_ENABLED": ("wled_enabled", lambda v: _parse_bool(v, True)),
            "H6870_WLED_PORT": ("wled_port", int),
            "H6870_WLED_MDNS": ("wled_mdns", lambda v: _parse_bool(v, True)),
            "H6870_WLED_AUDIOSYNC_PORT": ("wled_audiosync_port", int),
            "H6870_DATA_DIR": ("data_dir", str),
        }
        for env_key, (field_name, caster) in env_map.items():
            raw_val = environ.get(env_key)
            if raw_val is not None and raw_val != "":
                try:
                    data[field_name] = caster(raw_val)
                except ValueError:
                    _LOGGER.warning("Ignoring invalid %s=%r", env_key, raw_val)

        # Support H6870_IP or GOVEE_H6870_IP as convenience single-device seed
        devices = _device_entries(data.get("devices"))
        for ip_var in ("H6870_IP", "GOVEE_H6870_IP"):
            seed_ip = (environ.get(ip_var) or "").strip()
            if seed_ip and not any(d.get("ip") == seed_ip for d in devices):
                devices.append({"ip": seed_ip})
        data["devices"] = devices

        # 3. Explicit caller / CLI overrides take highest precedence
        if overrides:
            extra_ips = overrides.get("extra_ips")
            for k, v in overrides.items():
                if k == "extra_ips" or v is None:
                    continue
                data[k] = v
            if extra_ips:
                merged = list(data["devices"])
                for ip in extra_ips:
                    s_ip = str(ip).strip()
                    if s_ip and not any(d.get("ip") == s_ip for d in merged):
                        merged.append({"ip": s_ip})
                data["devices"] = merged

        return cls.from_mapping(data)


def build_arg_parser() -> argparse.ArgumentParser:
    """Create the CLI argument parser for ``govee-h6870-server``."""
    p = argparse.ArgumentParser(
        prog="govee-h6870-server",
        description="Wavefront Engine for local spatial lighting, effects and music sync.",
    )
    p.add_argument("--config", metavar="PATH", help="JSON options file (default: H6870_OPTIONS_FILE or /data/options.json)")
    p.add_argument("--data-dir", metavar="DIR", help="Directory for persistent devices.json, 3D maps, and pairing state")
    p.add_argument("--host", dest="api_host", help="HTTP/WS bind host (default: 0.0.0.0)")
    p.add_argument("--port", dest="api_port", type=int, help="HTTP/WS API & Web UI port (default: 8099)")
    p.add_argument("--ip", dest="extra_ips", action="append", metavar="IP", help="Seed H6870 LAN IP (repeatable)")
    p.add_argument("--builtin-drivers", type=_driver_names, metavar="NAMES",
                   help="Comma-separated built-ins (h6870,virtual) or none. Default: all installed")
    p.add_argument("--no-discover", dest="auto_discover", action="store_false", default=None, help="Disable discovery at startup")
    p.add_argument("--ddp-port", type=int, help="DDP UDP port, 0 to disable (default: 4048)")
    p.add_argument("--artnet-port", type=int, help="Art-Net UDP port, 0 to disable (default: 6454)")
    p.add_argument("--default-fps", type=int, help="Default stream FPS (default: 30)")
    p.add_argument("--max-fps", type=int, help="Max stream FPS (default: 50)")
    p.add_argument("--no-sendspin", dest="sendspin_enabled", action="store_false", default=None, help="Disable Music Assistant Sendspin bridge")
    p.add_argument("--sendspin-url", help="Sendspin WebSocket URL (default: ws://localhost:8927/sendspin)")
    p.add_argument("--sendspin-name", help="Sendspin client display name")
    p.add_argument("--sendspin-latency-ms", type=int, help="Initial Sendspin clock offset in ms (-500..2000)")
    p.add_argument("--no-wled", dest="wled_enabled", action="store_false", default=None, help="Disable Virtual WLED HTTP/mDNS/AudioSync bridge")
    p.add_argument("--wled-port", type=int, help="Dedicated Virtual WLED HTTP port, 0 to use API port only (default: 80)")
    p.add_argument("--no-wled-mdns", dest="wled_mdns", action="store_false", default=None, help="Disable _wled._tcp.local. mDNS advertisement")
    p.add_argument("--wled-audiosync-port", type=int, help="WLED AudioSync V2 UDP port, 0 to disable (default: 11988)")
    return p


def parse_cli_args(argv: Sequence[str] | None = None, *, env: Mapping[str, str] | None = None) -> EngineConfig:
    """Parse CLI arguments and merge with config file + environment variables."""
    ns = build_arg_parser().parse_args(argv)
    overrides = vars(ns)
    config_file = overrides.pop("config", None)
    return EngineConfig.from_sources(options_file=config_file, env=env, overrides=overrides)
