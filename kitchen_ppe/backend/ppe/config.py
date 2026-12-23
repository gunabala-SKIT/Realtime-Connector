"""PPE check settings. All from environment variables (kitchen_ppe/configs/.env)."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ..config import BASE_DIR, _get, _get_int, ensure_env_loaded

REPO = BASE_DIR.parent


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


def resolve_model_path(raw: str) -> Path:
    """Absolute as given; relative to the repo root otherwise (where yolo11n.pt lives)."""
    p = Path(raw)
    return p if p.is_absolute() else REPO / p


@dataclass
class PPEConfig:
    enabled: bool
    model: str                 # the kitchen PPE detector (hairnet/no_hairnet/glove/no_glove), trained in plan P1
    pose_model: str            # COCO keypoint model for head/hand positions; checks still run without it
    device: str                # "" = GPU if available
    conf: float                # PPE detector confidence
    pose_conf: float           # pose model person confidence
    kp_conf: float             # minimum keypoint confidence to use a keypoint
    imgsz: int
    check_interval_s: float    # seconds between checks (own thread; the video never waits)
    confirm_checks: int        # consecutive failing checks before a violation is logged
    cooldown_s: float          # don't re-log the same person/item within this, unless they complied in between
    min_person_px: int         # people shorter than this can't be judged
    hairnet_absence_counts: bool  # a clearly visible head with no hairnet seen counts as "missing"
    # hand-wash timer (ppe/wash.py) - runs on cameras with a wash-basin (sink) zone
    wash_min_s: float = 10.0      # one wash this long ticks the person as washed
    wash_gap_s: float = 4.0       # a break this short doesn't end a wash (checks are ~1 s apart)
    wash_join_s: float = 8.0      # a break up to this pauses the wash (not counted) instead of starting again
    wash_hands: str = "visible"   # hand rule: visible (every visible hand inside, >= 1) | 1 | 2
    wash_keep_s: float = 3600.0   # how long a person's wash record is kept after they were last seen
    wash_handover_s: float = 3.0  # a new number where one with wash time was lost this recently takes it over
    wash_brief_s: float = 2.0     # a number seen less than this, with no wash time, isn't listed
    entry_wash_s: float = 60.0    # after coming in over an entry line, wash within this or get a hand_wash alert (0 = no alert)
    wash_valid_s: float = 3600.0  # a tick lasts this long: someone who comes back in within it is already washed (0 = wash on every entry)
    reid: bool = True             # recognise people who come back, by their shirt colours (appearance.py)
    entry_mode: str = "appear"     # appear: any new person not recognised as coming back came in; line: crossing the entry line
    handoff_window_s: float = 30.0  # longest walk from one camera's way out to another's way in (plan H2)

    @classmethod
    def load(cls) -> "PPEConfig":
        ensure_env_loaded()
        return cls(
            enabled=_get_bool("KPPE_PPE_ENABLED", True),
            model=str(resolve_model_path(_get("KPPE_PPE_MODEL", "kitchen_ppe/models/ppe.pt") or "kitchen_ppe/models/ppe.pt")),
            pose_model=str(resolve_model_path(_get("KPPE_POSE_MODEL", "yolo11n-pose.pt") or "yolo11n-pose.pt")),
            device=_get("KPPE_PPE_DEVICE", "") or "",
            conf=_get_float("KPPE_PPE_CONF", 0.25),
            pose_conf=_get_float("KPPE_POSE_CONF", 0.4),
            kp_conf=_get_float("KPPE_KEYPOINT_CONF", 0.5),
            imgsz=_get_int("KPPE_PPE_IMGSZ", 640),
            check_interval_s=_get_float("KPPE_CHECK_INTERVAL_S", 1.0),
            confirm_checks=max(1, _get_int("KPPE_CONFIRM_CHECKS", 3)),
            cooldown_s=_get_float("KPPE_COOLDOWN_S", 300.0),
            min_person_px=_get_int("KPPE_MIN_PERSON_PX", 80),
            hairnet_absence_counts=_get_bool("KPPE_HAIRNET_ABSENCE_COUNTS", False),
            wash_min_s=_get_float("KPPE_WASH_MIN_S", 10.0),
            wash_gap_s=_get_float("KPPE_WASH_GAP_S", 4.0),
            wash_join_s=_get_float("KPPE_WASH_JOIN_S", 8.0),
            wash_hands=_get("KPPE_WASH_HANDS", "visible") or "visible",
            wash_keep_s=_get_float("KPPE_WASH_KEEP_S", 3600.0),
            wash_handover_s=_get_float("KPPE_WASH_HANDOVER_S", 3.0),
            wash_brief_s=_get_float("KPPE_WASH_BRIEF_S", 2.0),
            entry_wash_s=_get_float("KPPE_ENTRY_WASH_S", 60.0),
            wash_valid_s=_get_float("KPPE_WASH_VALID_S", 3600.0),
            reid=_get_bool("KPPE_REID", True),
            handoff_window_s=_get_float("KPPE_HANDOFF_WINDOW_S", 30.0),
            entry_mode=("line" if (_get("KPPE_ENTRY_MODE", "appear") or "").strip().lower() == "line" else "appear"),
        )
