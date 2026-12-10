"""Thin adapters around the two Ultralytics models, so the monitor depends only on two small
methods - and tests can hand it fakes with no GPU, weights or ultralytics import."""
from __future__ import annotations

from typing import Protocol

from .compliance import Detection
from .regions import Pose


class PPEDetector(Protocol):
    names: list[str]

    def detect(self, frame) -> list[Detection]: ...


class PoseEstimator(Protocol):
    def estimate(self, frame) -> list[Pose]: ...


class UltralyticsPPE:
    def __init__(self, path: str, device, conf: float, imgsz: int) -> None:
        from ultralytics import YOLO
        self.model = YOLO(path)
        self.names = [self.model.names[k] for k in sorted(self.model.names)]
        self.device, self.conf, self.imgsz = device, conf, imgsz

    def detect(self, frame) -> list[Detection]:
        r = self.model.predict(frame, imgsz=self.imgsz, conf=self.conf, device=self.device, verbose=False)[0]
        b = r.boxes
        if b is None or len(b) == 0:
            return []
        return [Detection(cls=self.model.names[int(c)], conf=float(p), box=tuple(float(v) for v in xy))
                for xy, c, p in zip(b.xyxy.tolist(), b.cls.tolist(), b.conf.tolist())]


class UltralyticsPose:
    def __init__(self, path: str, device, conf: float, imgsz: int) -> None:
        from ultralytics import YOLO
        self.model = YOLO(path)
        self.device, self.conf, self.imgsz = device, conf, imgsz

    def estimate(self, frame) -> list[Pose]:
        r = self.model.predict(frame, imgsz=self.imgsz, conf=self.conf, device=self.device, verbose=False)[0]
        if r.boxes is None or len(r.boxes) == 0 or r.keypoints is None:
            return []
        xy = r.keypoints.xy.tolist()
        kc = r.keypoints.conf.tolist() if r.keypoints.conf is not None else [[1.0] * len(k) for k in xy]
        return [Pose(box=tuple(float(v) for v in box), keypoints=[(float(x), float(y), float(c)) for (x, y), c in zip(pts, cs)])
                for box, pts, cs in zip(r.boxes.xyxy.tolist(), xy, kc)]
