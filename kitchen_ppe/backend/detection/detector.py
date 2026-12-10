"""Person detection + tracking + zone placement. Plugs into `CameraRunner.frame_hooks`, and hands
each processed frame and its people on to `listeners` (the PPE monitor).

Adapted from garment_cv's `ObjectDetector`, narrowed to the one COCO class this product needs from
a stock model: `person`. Hairnets and gloves are NOT detected here - no COCO class resembles them,
and pretending otherwise would be a confident-looking wrong answer. They come from the kitchen PPE
model (plan phase P1) and the compliance engine (`backend/ppe/`), which hangs off the people this
class tracks through `listeners`: every PPE decision needs a stable track id and the zones the
person is in.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, replace
from typing import Callable, Protocol

import cv2
import numpy as np

from .config import DetectionConfig

PERSON = "person"
_BOX = (60, 170, 60)
_NEEDS = (40, 140, 230)   # person who needs PPE here (BGR amber)
_ZONE = (240, 130, 40)

Box = tuple[float, float, float, float]


class _Placement(Protocol):
    zones: tuple[str, ...]
    requires: tuple[str, ...]


class _ZoneLookup(Protocol):
    def placement(self, camera_id: str, box: Box, frame_w: int, frame_h: int) -> _Placement: ...

    def zones_for_drawing(self, camera_id: str) -> list[tuple[str, list[list[float]], list[str]]]: ...


@dataclass(frozen=True)
class Person:
    conf: float
    box: Box                            # x1, y1, x2, y2 in the frame's own pixels
    track_id: int | None = None         # stable while tracking keeps sight of them; None if unconfirmed
    zones: tuple[str, ...] = ()         # every zone they count as inside
    requires: tuple[str, ...] = ()      # PPE required for them right now (union over those zones)


class PersonTracker:
    def __init__(self, cfg: DetectionConfig, logger, zones: _ZoneLookup | None = None) -> None:
        self.cfg = cfg
        self.log = logger
        self.zones = zones
        # Called as listener(camera_id, frame, ts, people) after every processed frame, on the capture
        # thread - so a listener must return quickly (the PPE monitor only copies the frame when due).
        self.listeners: list[Callable] = []
        self.model = None
        self._person_id: int | None = None
        self.device = "cpu"
        self._quantize = 16 if cfg.half else None
        self.enabled = False
        self.disabled_reason: str | None = "not started"

        self._lock = threading.Lock()
        self._people: list[Person] = []
        self._frame_size = (0, 0)
        self._annotated_jpeg: bytes | None = None
        self._ts = 0.0
        self._last_run = 0.0
        self.infer_ms = 0.0
        self.infer_count = 0

    # ------------------------------------------------------------------- setup
    def start(self) -> None:
        if not self.cfg.enabled:
            self.disabled_reason = "disabled (KPPE_DETECT_ENABLED=false)"
            self.log.info("Person detection disabled - %s", self.disabled_reason)
            return
        import torch
        from ultralytics import YOLO

        model = YOLO(self.cfg.model)
        names = {int(k): v for k, v in model.names.items()}
        pid = next((i for i, n in names.items() if n == PERSON), None)
        if pid is None:
            self.disabled_reason = f"{self.cfg.model} has no '{PERSON}' class - use a COCO model such as yolo11n.pt"
            self.log.warning("Person detection disabled - %s", self.disabled_reason)
            return
        self.device = self.cfg.device or (0 if torch.cuda.is_available() else "cpu")
        blank = np.zeros((self.cfg.imgsz, self.cfg.imgsz, 3), np.uint8)
        model.track(blank, persist=False, tracker=self.cfg.tracker, imgsz=self.cfg.imgsz,
                    device=self.device, quantize=self._quantize, verbose=False)  # warm-up
        self.model, self._person_id = model, pid
        self.enabled, self.disabled_reason = True, None
        self.log.info("Person tracking ready. model=%s device=%s tracker=%s", self.cfg.model, self.device,
                      self.cfg.tracker)

    # --------------------------------------------------------------------- hook
    def observe(self, camera_id: str, frame, ts: float) -> None:
        """`CameraRunner.frame_hooks` callback, throttled to `detect_interval_s`."""
        if not self.enabled or ts - self._last_run < self.cfg.detect_interval_s:
            return
        self._last_run = ts
        h, w = frame.shape[:2]
        people = self.place(camera_id, self.detect(frame), w, h)
        annotated = self._annotate(frame.copy(), people, camera_id)
        with self._lock:
            self._people, self._ts, self._annotated_jpeg, self._frame_size = people, ts, annotated, (w, h)
        for listener in self.listeners:
            try:
                listener(camera_id, frame, ts, people)
            except Exception:  # noqa: BLE001 - a failing listener must not stop tracking
                self.log.exception("person listener failed")

    def place(self, camera_id: str, people: list[Person], frame_w: int, frame_h: int) -> list[Person]:
        """Attach zones/requirements - pure post-processing, tested with hand-built `Person`s."""
        if self.zones is None:
            return people
        out = []
        for p in people:
            pl = self.zones.placement(camera_id, p.box, frame_w, frame_h)
            out.append(replace(p, zones=tuple(pl.zones), requires=tuple(pl.requires)))
        return out

    def detect(self, frame) -> list[Person]:
        """One frame through the tracker. Frames must arrive in order (`persist=True` keeps the
        tracker's state on the model between calls) - as they do from `observe()`."""
        t0 = time.perf_counter()
        r = self.model.track(frame, persist=True, tracker=self.cfg.tracker, imgsz=self.cfg.imgsz,
                             conf=self.cfg.conf, iou=self.cfg.iou, classes=[self._person_id],
                             device=self.device, quantize=self._quantize, verbose=False)[0]
        self.infer_ms = (time.perf_counter() - t0) * 1000
        self.infer_count += 1
        boxes = getattr(r, "boxes", None)
        if boxes is None or boxes.xyxy is None or len(boxes) == 0:
            return []
        ids = boxes.id.int().tolist() if boxes.id is not None else [None] * len(boxes)
        return [Person(conf=float(p), box=tuple(float(v) for v in b), track_id=tid)
                for b, p, tid in zip(boxes.xyxy.tolist(), boxes.conf.tolist(), ids)]

    def _annotate(self, frame, people: list[Person], camera_id: str) -> bytes:
        h, w = frame.shape[:2]
        if self.zones is not None:
            for name, points, requires in self.zones.zones_for_drawing(camera_id):
                pts = np.array([[int(x * w), int(y * h)] for x, y in points], np.int32)
                cv2.polylines(frame, [pts], True, _ZONE, 2)
                label = name + (f" ({', '.join(requires)})" if requires else "")
                x0, y0 = pts[0]
                cv2.putText(frame, label, (int(x0), max(int(y0) - 6, 12)), cv2.FONT_HERSHEY_SIMPLEX,
                            0.5, _ZONE, 1, cv2.LINE_AA)
        for p in people:
            x1, y1, x2, y2 = (int(v) for v in p.box)
            color = _NEEDS if p.requires else _BOX
            cv2.rectangle(frame, (x1, y1), (x2, y2), color, 2)
            label = f"#{p.track_id}" if p.track_id is not None else "person"
            if p.requires:
                label += " needs " + "+".join(p.requires)
            (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.5, 1)
            cv2.rectangle(frame, (x1, max(y1 - th - 8, 0)), (x1 + tw + 6, y1), color, -1)
            cv2.putText(frame, label, (x1 + 3, max(y1 - 5, 12)), cv2.FONT_HERSHEY_SIMPLEX, 0.5,
                        (255, 255, 255), 1, cv2.LINE_AA)
        if self.cfg.stream_max_width and frame.shape[1] > self.cfg.stream_max_width:
            scale = self.cfg.stream_max_width / frame.shape[1]
            frame = cv2.resize(frame, (self.cfg.stream_max_width, int(frame.shape[0] * scale)),
                               interpolation=cv2.INTER_AREA)
        ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, self.cfg.jpeg_quality])
        return buf.tobytes() if ok else b""

    # -------------------------------------------------------------- introspection
    def latest_jpeg(self) -> bytes | None:
        with self._lock:
            return self._annotated_jpeg

    def status(self) -> dict:
        with self._lock:
            people, ts, (fw, fh) = self._people, self._ts, self._frame_size
        return {
            "enabled": self.enabled, "disabled_reason": self.disabled_reason, "model": self.cfg.model,
            "device": str(self.device), "tracker": self.cfg.tracker,
            "infer_ms": round(self.infer_ms, 1), "infer_count": self.infer_count, "ts": ts or None,
            "frame": {"width": fw, "height": fh},
            "people": [{"track_id": p.track_id, "confidence": round(p.conf, 3), "box": [round(v, 1) for v in p.box],
                        "zones": list(p.zones), "requires": list(p.requires)} for p in people],
        }
