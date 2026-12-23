"""One camera and everything that works on its frames.

Each camera gets its own person tracker and its own PPE monitor: the tracker keeps its tracks on the
model between frames, and track ids, confirmation streaks and cooldowns all belong to one camera's
view. Zones and violations are shared stores, keyed by camera id.
"""
from __future__ import annotations

from dataclasses import dataclass

from .cameras.runner import CameraRunner
from .detection.detector import PersonTracker
from .ppe.monitor import PPEMonitor


@dataclass
class CameraUnit:
    runner: CameraRunner
    tracker: PersonTracker | None = None
    monitor: PPEMonitor | None = None

    @property
    def id(self) -> str:
        return self.runner.cfg.camera_id

    @property
    def name(self) -> str:
        return self.runner.cfg.camera_name

    def start(self, start_camera: bool = True) -> None:
        """Load the models, hook tracker -> camera and monitor -> tracker, then start the camera."""
        if self.monitor is not None:
            self.monitor.camera_id = self.id   # its zones (e.g. a wash basin) are known before the first frame
        if self.tracker is not None:
            self.tracker.start()
            if self.tracker.enabled:
                self.runner.frame_hooks.append(self.tracker.observe)
                if self.monitor is not None:
                    self.monitor.start()
                    if self.monitor.enabled:
                        self.tracker.listeners.append(self.monitor.observe)
            elif self.monitor is not None:
                self.monitor.disabled_reason = "person tracking is off, and every PPE check needs a tracked person"
        if start_camera and self.runner.cfg.source:
            self.runner.start()  # keeps retrying in the background even if the first connect fails

    def stop(self) -> None:
        self.runner.stop()
        if self.monitor is not None:
            self.monitor.stop()
