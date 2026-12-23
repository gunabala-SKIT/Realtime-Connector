"""Camera connection settings, all from environment variables. Copied from garment_cv.

Nothing here is hard-coded: the camera source,
credentials, timeouts and reconnect policy all come from `KPPE_*` environment variables,
loaded from `kitchen_ppe/configs/.env` if present.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from ..config import _get, _get_int, ensure_env_loaded

CRED_RE = re.compile(r"(rtsp://[^:/@\s]+:)[^@\s]*(@)", re.IGNORECASE)


def redact_url(url: str) -> str:
    """``rtsp://user:pass@host`` -> ``rtsp://user:***@host``. Safe to put in logs or the API."""
    return CRED_RE.sub(r"\1***\2", url)


def _get_float(name: str, default: float) -> float:
    try:
        return float(_get(name, str(default)))
    except (TypeError, ValueError):
        return default


def _get_opt_int(name: str) -> int | None:
    v = _get(name)
    if v is None:
        return None
    try:
        return int(v)
    except ValueError:
        return None


MAX_CAMERAS = 4
# Keys that identify one camera: a further camera never inherits these from camera 1.
_OWN_KEYS = {"KPPE_CAMERA_ID", "KPPE_CAMERA_NAME", "KPPE_CAMERA_SOURCE", "KPPE_CAMERA_USER", "KPPE_CAMERA_PASSWORD"}


def _camera_number(prefix: str) -> int:
    m = re.fullmatch(r"CAM(\d+)_", prefix)
    return int(m.group(1)) if m else 1


def load_cameras() -> list["CameraConfig"]:
    """Camera 1 from ``KPPE_*``, plus each ``CAM2_``..``CAM4_`` camera whose
    ``CAMn_KPPE_CAMERA_SOURCE`` is set. Raises ValueError if two cameras share an id."""
    ensure_env_loaded()
    cams = [CameraConfig.load()]
    cams += [CameraConfig.load(f"CAM{n}_") for n in range(2, MAX_CAMERAS + 1) if _get(f"CAM{n}_KPPE_CAMERA_SOURCE")]
    ids = [c.camera_id for c in cams]
    if len(set(ids)) != len(ids):
        raise ValueError(f"two cameras share an id ({', '.join(ids)}); give each its own CAMn_KPPE_CAMERA_ID")
    return cams


@dataclass
class CameraConfig:
    camera_id: str
    camera_name: str
    source: str                      # webcam index ("0"), rtsp://.../udp/http URL, or a local video file path
    camera_user: str
    camera_password: str
    rtsp_transport: str              # "tcp" | "udp"
    open_timeout_ms: int
    read_retry_limit: int
    reconnect_wait_seconds: float
    reconnect_max_attempts: int      # 0 = unlimited
    startup_max_attempts: int
    capture_buffer: int | None
    ffmpeg_loglevel: str | None
    stream_max_width: int            # 0 = no resize before encoding for the live view
    jpeg_quality: int

    @classmethod
    def load(cls, prefix: str = "") -> "CameraConfig":
        """Load one camera. Camera 1 reads ``KPPE_*``; pass e.g. ``prefix="CAM2_"`` to load a
        second camera from ``CAM2_KPPE_CAMERA_SOURCE`` etc. (see `load_cameras`).

        A further camera has its own identity (id, name, source, user, password: never taken from
        camera 1) but inherits camera 1's connection settings (transport, timeouts, stream size...)
        unless it sets its own ``CAMn_`` value."""
        ensure_env_loaded()
        n = _camera_number(prefix)

        def g(name: str, default: str | None = None) -> str | None:
            if prefix and name not in _OWN_KEYS:
                default = _get(name, default)
            return _get(f"{prefix}{name}", default)

        def gi(name: str, default: int) -> int:
            if prefix:
                default = _get_int(name, default)
            return _get_int(f"{prefix}{name}", default)

        transport = (g("KPPE_RTSP_TRANSPORT", "tcp") or "tcp").lower()
        if transport not in ("tcp", "udp"):
            transport = "tcp"
        reconnect_wait = _get_float("KPPE_RECONNECT_WAIT_SECONDS", 3.0)
        buffer = _get_opt_int("KPPE_CAPTURE_BUFFER")
        if prefix:
            reconnect_wait = _get_float(f"{prefix}KPPE_RECONNECT_WAIT_SECONDS", reconnect_wait)
            own_buffer = _get_opt_int(f"{prefix}KPPE_CAPTURE_BUFFER")
            buffer = own_buffer if own_buffer is not None else buffer

        return cls(
            camera_id=g("KPPE_CAMERA_ID", f"camera-{n}") or f"camera-{n}",
            camera_name=g("KPPE_CAMERA_NAME", f"Camera {n}") or f"Camera {n}",
            source=g("KPPE_CAMERA_SOURCE", "") or "",
            camera_user=g("KPPE_CAMERA_USER", "") or "",
            camera_password=g("KPPE_CAMERA_PASSWORD", "") or "",
            rtsp_transport=transport,
            open_timeout_ms=gi("KPPE_OPEN_TIMEOUT_MS", 8000),
            read_retry_limit=gi("KPPE_READ_RETRY_LIMIT", 5),
            reconnect_wait_seconds=reconnect_wait,
            reconnect_max_attempts=gi("KPPE_RECONNECT_MAX_ATTEMPTS", 0),
            startup_max_attempts=max(1, gi("KPPE_STARTUP_MAX_ATTEMPTS", 3)),
            capture_buffer=buffer,
            ffmpeg_loglevel=g("KPPE_FFMPEG_LOGLEVEL"),
            stream_max_width=gi("KPPE_STREAM_MAX_WIDTH", 960),
            jpeg_quality=max(10, min(100, gi("KPPE_JPEG_QUALITY", 80))),
        )

    # ------------------------------------------------------------------ source
    @property
    def is_network_url(self) -> bool:
        return "://" in self.source

    @property
    def is_webcam_index(self) -> bool:
        return self.source.isdigit()

    @property
    def is_file_source(self) -> bool:
        return bool(self.source) and not self.is_webcam_index and not self.is_network_url

    def opencv_source(self):
        """The argument for ``cv2.VideoCapture``: webcam index, file path, or URL (credentials
        merged in if given separately, so they never need to sit in ``KPPE_CAMERA_SOURCE`` itself)."""
        if self.is_webcam_index:
            return int(self.source)
        if self.is_network_url:
            return self._url_with_credentials()
        return self.source

    def _url_with_credentials(self) -> str:
        scheme, rest = self.source.split("://", 1)
        has_creds = "@" in rest.split("/", 1)[0]
        if has_creds or not (self.camera_user or self.camera_password):
            return self.source
        user, password = quote(self.camera_user, safe=""), quote(self.camera_password, safe="")
        return f"{scheme}://{user}:{password}@{rest}"

    @property
    def safe_source(self) -> str:
        """Credential-masked description of the source - safe for logs, the API and screenshots."""
        if self.is_network_url:
            return redact_url(self._url_with_credentials())
        return self.source

    def ffmpeg_capture_options(self) -> str:
        timeout_us = max(self.open_timeout_ms, 1000) * 1000
        opts = [
            f"rtsp_transport;{self.rtsp_transport}",
            f"timeout;{timeout_us}",
            "max_delay;500000",       # 0.5s reorder window - tolerates network jitter
            "rtsp_flags;prefer_tcp",
        ]
        return "|".join(opts)

    _FFMPEG_LOGLEVELS = {
        "quiet": "-8", "panic": "0", "fatal": "8", "error": "16",
        "warning": "24", "info": "32", "verbose": "40", "debug": "48",
    }

    def opencv_ffmpeg_loglevel(self) -> str | None:
        if not self.ffmpeg_loglevel:
            return None
        v = self.ffmpeg_loglevel.strip().lower()
        if v in self._FFMPEG_LOGLEVELS:
            return self._FFMPEG_LOGLEVELS[v]
        return v if v.lstrip("-").isdigit() else None
