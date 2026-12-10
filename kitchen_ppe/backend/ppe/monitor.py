"""The PPE check: hairnet and gloves, per tracked person, about once a second.

Hangs off `PersonTracker.listeners` - so every decision has a track id and the zones the person is
in - and adds two models of its own: the kitchen PPE detector (plan P1) and a pose model for head
and hand positions (regions.py). The models run on this monitor's own thread; `observe()` on the
capture thread only copies a frame when a check is due, so the live video never waits.

Each check, for each tracked person standing in a zone:
  1. match their box to a pose detection -> head box and hand boxes (or None: fallback regions)
  2. re-resolve their zones with the real hand positions (is a WRIST over the prep table?)
  3. assess each required item (compliance.assess_person) -> worn / missing / not_seen / unknown
  4. ViolationTracker confirms an item after N consecutive failing checks (+ cooldown)
  5. a confirmed violation is stored with an annotated evidence snapshot

Without the PPE model file the monitor stays off and says why (the rest of the app runs). Without
the pose model it still runs, on fixed body regions, where only explicit evidence (a detected bare
head / bare hand) can fail a person - absence of a hairnet needs a head the pose model located.
"""
from __future__ import annotations

import threading
import time
from pathlib import Path

import cv2
import numpy as np

from ..violations.store import Violation, ViolationStore
from ..zones.resolver import ZoneResolver
from .compliance import MISSING, UNKNOWN, WORN, Assessment, ViolationTracker, assess_person, item_of
from .config import PPEConfig
from .models import PPEDetector, PoseEstimator
from .regions import BodyParts, body_parts, match_poses

_RED, _GREEN, _AMBER, _WHITE = (60, 60, 220), (70, 170, 70), (40, 150, 230), (255, 255, 255)
_ITEM_TEXT = {"hairnet": "no hairnet", "gloves": "no gloves"}


class PPEMonitor:
    def __init__(self, cfg: PPEConfig, resolver: ZoneResolver, store: ViolationStore, logger,
                 ppe: PPEDetector | None = None, pose: PoseEstimator | None = None) -> None:
        self.cfg = cfg
        self.resolver = resolver
        self.store = store
        self.log = logger
        self.ppe, self.pose = ppe, pose
        self.enabled = False
        self.disabled_reason: str | None = "not started"
        self.pose_note: str | None = None
        self.detectable: set[str] = set()   # items the loaded PPE model can actually see
        absence = {"hairnet"} if cfg.hairnet_absence_counts else set()
        self.tracker = ViolationTracker(cfg.confirm_checks, cfg.cooldown_s, absence_is_evidence=absence)
        self._cv = threading.Condition()
        self._job: tuple | None = None
        self._busy = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_submit = float("-inf")
        self._lock = threading.Lock()
        self.checks_run = 0
        self.violations_logged = 0
        self.infer_ms = 0.0
        self.live: dict = {"ts": None, "people": []}

    # --------------------------------------------------------------- control
    def start(self, run_thread: bool = True) -> None:
        if not self.cfg.enabled:
            self.disabled_reason = "disabled (KPPE_PPE_ENABLED=false)"
            self.log.info("PPE checks disabled - %s", self.disabled_reason)
            return
        device = None
        if self.ppe is None or self.pose is None:
            import torch
            device = self.cfg.device or (0 if torch.cuda.is_available() else "cpu")
        if self.ppe is None:
            path = Path(self.cfg.model)
            if not path.is_file():
                self.disabled_reason = (f"No kitchen PPE model at {path}. The hairnet/glove model is trained in "
                                        "plan phase P1; set KPPE_PPE_MODEL once it exists.")
                self.log.warning("PPE checks disabled - %s", self.disabled_reason)
                return
            from .models import UltralyticsPPE
            self.ppe = UltralyticsPPE(str(path), device, self.cfg.conf, self.cfg.imgsz)
        self.detectable = {m[0] for m in (item_of(n) for n in self.ppe.names) if m is not None}
        if not self.detectable:
            self.disabled_reason = (f"{Path(self.cfg.model).name} isn't a kitchen PPE model - none of its classes "
                                    f"({', '.join(self.ppe.names)}) is a hairnet or glove class")
            self.log.warning("PPE checks disabled - %s", self.disabled_reason)
            return
        if self.pose is None:
            pose_path = Path(self.cfg.pose_model)
            if pose_path.is_file():
                from .models import UltralyticsPose
                self.pose = UltralyticsPose(str(pose_path), device, self.cfg.pose_conf, self.cfg.imgsz)
            else:
                self.pose_note = (f"No pose model at {pose_path}, so heads and hands are estimated from the body box. "
                                  "Only a detected bare head or bare hand can fail a person.")
                self.log.warning("PPE checks without pose - %s", self.pose_note)
        blank = np.zeros((self.cfg.imgsz, self.cfg.imgsz, 3), np.uint8)
        self.ppe.detect(blank)  # warm-up
        if self.pose is not None:
            self.pose.estimate(blank)
        self.enabled, self.disabled_reason = True, None
        if run_thread:
            self._thread = threading.Thread(target=self._run, name="ppe", daemon=True)
            self._thread.start()
        self.log.info("PPE checks ready. items=%s pose=%s every %.1fs, confirm after %d checks",
                      sorted(self.detectable), self.pose is not None, self.cfg.check_interval_s, self.cfg.confirm_checks)

    def stop(self) -> None:
        self._stop.set()
        with self._cv:
            self._cv.notify_all()
        if self._thread is not None:
            self._thread.join(timeout=5.0)

    # ------------------------------------------------------------------ hook
    def observe(self, camera_id: str, frame, ts: float, people) -> None:
        """`PersonTracker.listeners` callback (capture thread). Cheap unless a check is due."""
        if not self.enabled or ts - self._last_submit < self.cfg.check_interval_s:
            return
        with self._cv:
            if self._busy or self._job is not None:
                return  # previous check still running - skip rather than queue up stale frames
            self._job = (camera_id, frame.copy(), ts, list(people))
            self._last_submit = ts
            self._cv.notify()

    def _run(self) -> None:
        while not self._stop.is_set():
            with self._cv:
                while self._job is None and not self._stop.is_set():
                    self._cv.wait(0.5)
                if self._stop.is_set():
                    return
                job, self._job, self._busy = self._job, None, True
            try:
                self.check(*job)
            except Exception:  # noqa: BLE001 - one bad frame must not kill the monitor
                self.log.exception("PPE check failed")
            finally:
                with self._cv:
                    self._busy = False

    # ----------------------------------------------------------------- check
    def check(self, camera_id: str, frame, ts: float, people) -> list[Violation]:
        """One compliance check on one frame. Public so tests (and offline evaluation) can drive it
        synchronously with fake models."""
        t0 = time.perf_counter()
        h, w = frame.shape[:2]
        candidates = [p for p in people if p.track_id is not None and p.zones]
        recorded: list[Violation] = []
        live: list[dict] = []
        if candidates:
            poses = self.pose.estimate(frame) if self.pose is not None else []
            dets = self.ppe.detect(frame)
            matched = match_poses([p.box for p in candidates], poses)
            all_boxes = [p.box for p in people]
            for person, pose in zip(candidates, matched):
                parts = body_parts(pose, self.cfg.kp_conf) if pose is not None else None
                hand_pts = [hd.point for hd in parts.hands] if parts is not None else None
                pl = self.resolver.placement(camera_id, person.box, w, h, hand_points=hand_pts)
                judged = [i for i in pl.requires if i in self.detectable]
                others = [b for b in all_boxes if b is not person.box]
                a = assess_person(person.box, parts, dets, judged, self.cfg.min_person_px, others)
                for i in pl.requires:
                    a.status.setdefault(i, UNKNOWN)   # required, but this model can't see it
                confirmed = self.tracker.update(person.track_id, a.status, ts)
                if confirmed:
                    zone = ", ".join(dict.fromkeys(pl.zone_for[i] for i in confirmed if i in pl.zone_for)) or None
                    snap = self._snapshot(frame, person.box, parts, a, confirmed, person.track_id, zone, ts)
                    v = self.store.record(camera_id=camera_id, track_id=person.track_id, zone=zone,
                                          items=confirmed, snapshot_jpeg=snap, now=ts)
                    recorded.append(v)
                    self.log.warning("PPE violation #%d: track %s, %s, zone %s", v.id, person.track_id,
                                     ", ".join(_ITEM_TEXT.get(i, i) for i in confirmed), zone)
                live.append({
                    "track_id": person.track_id, "box": [round(v, 1) for v in person.box],
                    "zones": list(pl.zones), "requires": list(pl.requires), "status": dict(a.status),
                    "hands": [{"side": s, "status": st} for s, st in a.hands],
                    "streak": {i: self.tracker.streak(person.track_id, i) for i in pl.requires},
                    "pose": parts is not None,
                    "head": [round(v, 1) for v in parts.head] if parts and parts.head else None,
                    "hand_boxes": [[round(v, 1) for v in hd.box] for hd in parts.hands] if parts else [],
                })
        self.tracker.prune(ts)
        with self._lock:
            self.checks_run += 1
            self.violations_logged += len(recorded)
            self.infer_ms = (time.perf_counter() - t0) * 1000
            self.live = {"ts": ts, "frame": {"width": w, "height": h}, "people": live}
        return recorded

    # -------------------------------------------------------------- evidence
    def _snapshot(self, frame, box, parts: BodyParts | None, a: Assessment, items: list[str],
                  track_id: int, zone: str | None, ts: float) -> bytes:
        img = frame.copy()
        x1, y1, x2, y2 = (int(v) for v in box)
        cv2.rectangle(img, (x1, y1), (x2, y2), _RED, 3)
        if parts is not None:
            if parts.head is not None:
                hx1, hy1, hx2, hy2 = (int(v) for v in parts.head)
                cv2.rectangle(img, (hx1, hy1), (hx2, hy2), _AMBER, 1)
            for hd in parts.hands:
                hx1, hy1, hx2, hy2 = (int(v) for v in hd.box)
                cv2.rectangle(img, (hx1, hy1), (hx2, hy2), _AMBER, 1)
        for d in a.evidence:
            neg = bool(item_of(d.cls) and item_of(d.cls)[1])
            dx1, dy1, dx2, dy2 = (int(v) for v in d.box)
            cv2.rectangle(img, (dx1, dy1), (dx2, dy2), _RED if neg else _GREEN, 2)
            cv2.putText(img, f"{d.cls} {d.conf:.2f}", (dx1, max(dy1 - 4, 12)), cv2.FONT_HERSHEY_SIMPLEX, 0.45,
                        _RED if neg else _GREEN, 1, cv2.LINE_AA)
        caption = (f"Person #{track_id} - " + ", ".join(_ITEM_TEXT.get(i, i) for i in items)
                   + (f" - {zone}" if zone else "") + " - " + time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts)))
        bar = max(28, img.shape[0] // 22)
        scale = bar / 50
        (tw, _), _ = cv2.getTextSize(caption, cv2.FONT_HERSHEY_SIMPLEX, scale, 1)
        scale *= min(1.0, (img.shape[1] - 16) / max(tw, 1))   # shrink to fit the frame width
        cv2.rectangle(img, (0, img.shape[0] - bar), (img.shape[1], img.shape[0]), (20, 20, 20), -1)
        cv2.putText(img, caption, (8, img.shape[0] - bar // 3), cv2.FONT_HERSHEY_SIMPLEX, scale, _WHITE, 1, cv2.LINE_AA)
        ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 85])
        return buf.tobytes() if ok else b""

    # ---------------------------------------------------------------- status
    def status(self) -> dict:
        with self._lock:
            live, checks, logged, ms = self.live, self.checks_run, self.violations_logged, self.infer_ms
        return {
            "enabled": self.enabled, "disabled_reason": self.disabled_reason,
            "model": self.cfg.model, "classes": list(self.ppe.names) if self.ppe is not None else [],
            "detectable_items": sorted(self.detectable),
            "pose": self.pose is not None, "pose_note": self.pose_note,
            "check_interval_s": self.cfg.check_interval_s, "confirm_checks": self.cfg.confirm_checks,
            "cooldown_s": self.cfg.cooldown_s, "checks_run": checks, "violations_logged": logged,
            "infer_ms": round(ms, 1), "live": live,
        }


__all__ = ["PPEMonitor", "WORN", "MISSING", "UNKNOWN"]
