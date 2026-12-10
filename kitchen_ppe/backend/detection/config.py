"""Person detection + tracking settings. All from environment variables, nothing hard-coded."""
from __future__ import annotations

from dataclasses import dataclass

from ..config import _get, _get_int, ensure_env_loaded

VALID_TRACKERS = ("bytetrack.yaml", "botsort.yaml")


def _get_float(name: str, default: float) -> float:
    try:
        return float(_get(name, str(default)))
    except (TypeError, ValueError):
        return default


def _get_bool(name: str, default: bool) -> bool:
    v = _get(name)
    if v is None:
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


@dataclass
class DetectionConfig:
    enabled: bool
    model: str                # COCO-pretrained YOLO; only its `person` class is used
    device: str               # "" = auto (GPU if available, else CPU)
    conf: float
    iou: float
    imgsz: int
    half: bool                # keep False on GTX 16-series cards (NaNs under FP16)
    detect_interval_s: float  # minimum time between inference runs, so detection never stalls capture
    tracker: str              # "botsort.yaml" (default, adds re-identification) or "bytetrack.yaml"
    stream_max_width: int
    jpeg_quality: int

    @classmethod
    def load(cls) -> "DetectionConfig":
        ensure_env_loaded()
        tracker = (_get("KPPE_TRACKER", "botsort.yaml") or "botsort.yaml").strip().lower()
        return cls(
            enabled=_get_bool("KPPE_DETECT_ENABLED", True),
            model=_get("KPPE_PERSON_MODEL", "yolo11n.pt") or "yolo11n.pt",
            device=_get("KPPE_DETECT_DEVICE", "") or "",
            conf=_get_float("KPPE_DETECT_CONF", 0.4),
            iou=_get_float("KPPE_DETECT_IOU", 0.5),
            imgsz=_get_int("KPPE_DETECT_IMGSZ", 640),
            half=_get_bool("KPPE_DETECT_HALF", False),
            detect_interval_s=_get_float("KPPE_DETECT_INTERVAL_S", 0.3),
            tracker=tracker if tracker in VALID_TRACKERS else "botsort.yaml",
            stream_max_width=_get_int("KPPE_DETECT_STREAM_MAX_WIDTH", 960),
            jpeg_quality=max(10, min(100, _get_int("KPPE_DETECT_JPEG_QUALITY", 80))),
        )
