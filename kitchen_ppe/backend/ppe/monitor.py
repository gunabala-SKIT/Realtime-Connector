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

On a camera with a wash-basin (`sink`) zone, every tracked person's hand positions also feed the
hand-wash timer (wash.py), using the same pose result - no extra model. Gloves aren't checked for a
person with a hand in the basin (hands are washed bare), and their gloves count starts again there.

On a camera that also has an entry line (plan §2.1b), every tracker update (`observe`, not just
the checks) tests each person's feet against it (entry.py). Someone who comes in must wash; if
they haven't within `entry_wash_s`, the check logs a `hand_wash` violation with the photo taken at
the line.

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
from ..zones.geometry import at_way, point_in_polygon
from ..zones.resolver import ZoneResolver
from .compliance import MISSING, UNKNOWN, WORN, Assessment, ViolationTracker, assess_person, item_of
from .config import PPEConfig
from .models import PPEDetector, PoseEstimator
from .regions import BodyParts, body_parts, match_poses
from .appearance import shirt_signature
from .entry import EntryWatcher, feet
from .wash import WashTracker

_RED, _GREEN, _AMBER, _WHITE = (60, 60, 220), (70, 170, 70), (40, 150, 230), (255, 255, 255)
_ITEM_TEXT = {"hairnet": "no hairnet", "gloves": "no gloves", "hand_wash": "no hand wash"}


class PPEMonitor:
    def __init__(self, cfg: PPEConfig, resolver: ZoneResolver, store: ViolationStore, logger,
                 ppe: PPEDetector | None = None, pose: PoseEstimator | None = None, handoff=None) -> None:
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
        # Failed checks are counted per person (see _key), and remembered while they're out for a
        # while, so a person who comes back carries on from their count and their cooldown.
        self.tracker = ViolationTracker(cfg.confirm_checks, cfg.cooldown_s, stale_s=max(30.0, cfg.cooldown_s),
                                        absence_is_evidence=absence)
        self.wash = WashTracker(cfg.wash_min_s, cfg.wash_gap_s, cfg.wash_hands, cfg.wash_keep_s,
                                cfg.wash_handover_s, cfg.wash_brief_s, cfg.entry_wash_s,
                                valid_s=cfg.wash_valid_s, reid=cfg.reid)
        self.wash.cross = handoff     # shared by every camera: people walking between cameras (plan H2)
        self.handoff = handoff
        self.entry = EntryWatcher()
        self.entries_seen = 0
        self._recent: dict[int, tuple[float, dict]] = {}   # track -> (last ts, item -> last 3 results)
        self.camera_id: str | None = None   # set by the first frame this monitor sees
        self.wash_in_view: set[int] = set()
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
    def apply_tuning(self) -> None:
        """Take over the settings in `cfg` that can change while running (tuning.py). Each is read
        afresh on every check, so counts and washes under way simply go on by the new value."""
        self.tracker.confirm_checks = self.cfg.confirm_checks
        self.tracker.absence_is_evidence = {"hairnet"} if self.cfg.hairnet_absence_counts else set()
        self.wash.min_s, self.wash.valid_s = float(self.cfg.wash_min_s), float(self.cfg.wash_valid_s)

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
        self.camera_id = camera_id
        if self.enabled:
            try:
                self._watch_entry(camera_id, frame, ts, people)
            except Exception:  # noqa: BLE001 - the entry line must never stop the checks
                self.log.exception("entry line check failed")
        if not self.enabled or ts - self._last_submit < self.cfg.check_interval_s:
            return
        with self._cv:
            if self._busy or self._job is not None:
                return  # previous check still running - skip rather than queue up stale frames
            self._job = (camera_id, frame.copy(), ts, list(people))
            self._last_submit = ts
            self._cv.notify()

    def entry_reason(self, camera_id: str | None) -> str | None:
        """Why the entry-line check isn't running on this camera, or None if it is."""
        if camera_id is None or not self.resolver.entry_lines(camera_id):
            return "no entry line on this camera - draw one on the Zones page"
        if self.pose is None:
            return "needs the pose model, for the hand-wash timer"
        if not self.resolver.sinks(camera_id):
            return "needs a wash basin zone on this camera, so people can wash"
        return None

    def _camera_name(self, camera_id) -> str:
        return self.handoff.name(camera_id) if self.handoff is not None else str(camera_id or "camera")

    def _watch_entry(self, camera_id: str, frame, ts: float, people) -> None:
        lines = self.resolver.entry_lines(camera_id)
        if not lines or self.entry_reason(camera_id) is not None:
            return
        h, w = frame.shape[:2]
        tracked = [p for p in people if p.track_id is not None]
        events = self.entry.update(lines, [(p.track_id, feet(p.box, w, h)) for p in tracked], ts)
        if not events:
            return
        boxes = {p.track_id: p.box for p in tracked}
        for tid, way, line in events:
            if way == "in":
                how = self.wash.enter(tid, ts, line, frame.copy(), boxes.get(tid))
                if how == "new":
                    self.entries_seen += 1
                    self.log.info("[%s] Person #%s came in over %s: hands must be washed within %.0f s",
                                  self._camera_name(camera_id), tid, line, self.cfg.entry_wash_s)
                elif how == "washed":
                    self.log.info("[%s] Person #%s came back in over %s: hands already washed", self._camera_name(camera_id), tid, line)
            else:
                b = boxes.get(tid)
                self.wash.exit(tid, ts, (b[0] / w, b[1] / h, b[2] / w, b[3] / h) if b is not None else None,
                               set(boxes))
                self.log.info("[%s] Person #%s went out over %s", self._camera_name(camera_id), tid, line)

    def _alert_unwashed(self, camera_id: str, frame, ts: float, in_view) -> list[Violation]:
        out = []
        for d in self.wash.due(ts, in_view):
            img = d["frame"] if d["frame"] is not None else frame
            box = d["box"] or (0, 0, img.shape[1] - 1, img.shape[0] - 1)
            why = "no hand wash" + (f" (wash too short: {d['best_s']:.0f} s)" if d["best_s"] > 0 else "")
            snap = self._wash_snapshot(img, box, d.get("person") or f"#{d['track_id']}", why, d["line"], d["entered_at"])
            v = self.store.record(camera_id=camera_id, track_id=d["track_id"], zone=d["line"],
                                  items=["hand_wash"], snapshot_jpeg=snap, now=ts)
            out.append(v)
            self.wash.note_violation(d["track_id"], v.id, ["hand_wash"], ts)
            self.log.warning("[%s] Hand-wash violation #%d: track %s came in over %s at %s, %s", self._camera_name(camera_id), v.id, d["track_id"],
                             d["line"], time.strftime("%H:%M:%S", time.localtime(d["entered_at"])), why)
        return out

    def _key(self, track_id: int) -> int:
        """Who the PPE count belongs to: the person (their first number, kept by the wash timer
        across renumbering and returns), not the tracker's number of the moment (plan §2.1e). A
        count kept under this number before the person was recognised is added to theirs."""
        key = self.wash.person_key(track_id)
        if key != track_id:
            self.tracker.absorb(track_id, key)
        return key

    def _steady(self, track_id: int, status: dict, ts: float) -> dict:
        """What to show for each item: the result at least 2 of the last 3 checks agree on; when they
        don't agree, what was shown before. One odd check (head turned, bent over the basin) doesn't
        flip the badge. Display only: the violation rule (3 failed checks in a row) is unchanged."""
        _, hist = self._recent.get(track_id, (ts, {}))
        out = {}
        for item, st in status.items():
            seen, shown = hist.get(item, ([], None))
            seen = (seen + [st])[-3:]
            best = max(set(seen), key=seen.count)
            shown = best if seen.count(best) >= 2 else (shown or st)
            hist[item] = (seen, shown)
            out[item] = shown
        self._recent[track_id] = (ts, hist)
        return out

    def _wash_snapshot(self, frame, box, who: str, why: str, line: str | None, entered_at: float) -> bytes:
        img = frame.copy()
        x1, y1, x2, y2 = (int(v) for v in box)
        cv2.rectangle(img, (x1, y1), (x2, y2), _RED, 3)
        caption = (f"Person {who} - {why} - came in over {line or 'the entry line'} "
                   + time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(entered_at)))
        bar = max(28, img.shape[0] // 22)
        scale = bar / 50
        (tw, _), _ = cv2.getTextSize(caption, cv2.FONT_HERSHEY_SIMPLEX, scale, 1)
        scale *= min(1.0, (img.shape[1] - 16) / max(tw, 1))
        cv2.rectangle(img, (0, img.shape[0] - bar), (img.shape[1], img.shape[0]), (20, 20, 20), -1)
        cv2.putText(img, caption, (8, img.shape[0] - bar // 3), cv2.FONT_HERSHEY_SIMPLEX, scale, _WHITE, 1, cv2.LINE_AA)
        ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 85])
        return buf.tobytes() if ok else b""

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
        self.camera_id = camera_id
        h, w = frame.shape[:2]
        candidates = [p for p in people if p.track_id is not None and p.zones]
        sinks = self.resolver.sinks(camera_id)
        self.wash.camera_id = camera_id
        ways_out = self.resolver.ways(camera_id, "way_out") if self.handoff is not None else []
        ways_in = self.resolver.ways(camera_id, "way_in") if self.handoff is not None else []
        followed = bool(sinks or ways_out or ways_in) and self.pose is not None   # per-person records kept
        washers = [p for p in people if p.track_id is not None] if followed else []
        recorded: list[Violation] = []
        live: list[dict] = []
        poses = self.pose.estimate(frame) if self.pose is not None and (candidates or washers) else []
        at_basin: set[int] = set()
        lines = self.resolver.entry_lines(camera_id) if washers or sinks else []
        self.wash.appear_entries = self.cfg.entry_mode == "appear" and bool(lines) and bool(sinks) and self.pose is not None
        if lines:
            self.wash.appear_name = lines[0][0]
        if washers:
            ids_in_view = {p.track_id for p in washers}
            hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV) if self.cfg.reid else None
            for person, pose in zip(washers, match_poses([p.box for p in washers], poses)):
                parts = body_parts(pose, self.cfg.kp_conf) if pose is not None else None
                pts = [hd.point for hd in parts.hands] if parts is not None else []
                inside = sum(1 for x, y in pts if any(point_in_polygon(x / w, y / h, s) for s in sinks))
                x1, y1, x2, y2 = person.box
                look = None
                if hsv is not None and pose is not None:
                    look = shirt_signature(hsv, pose.keypoints, person.box,
                                           [o.box for o in people if o is not person], self.cfg.kp_conf)
                feet_at, fbox = ((x1 + x2) / 2 / w, y2 / h), (x1 / w, y1 / h, x2 / w, y2 / h)
                r = self.wash.update(person.track_id, ts, hands_in_sink=inside, hands_seen=len(pts),
                                     box=fbox, in_view=ids_in_view, look=look,
                                     way_in=any(at_way(z, feet_at, fbox) for z in ways_in),
                                     way_out=any(at_way(z, feet_at, fbox) for z in ways_out))
                if self.wash.set_entry_photo(r.track_id, frame, person.box):
                    self.log.info("[%s] Person %s came in (first seen %s): hands must be washed within %.0f s",
                                  self._camera_name(camera_id), r.label or f"#{r.track_id}", time.strftime("%H:%M:%S", time.localtime(r.entered_at)),
                                  self.cfg.entry_wash_s)
                if inside:
                    at_basin.add(person.track_id)
        self.wash.prune(ts, {p.track_id for p in washers} if followed else None)
        for text in self.wash.take_decisions():
            self.log.info("Re-ID [%s] %s", self._camera_name(camera_id), text)
        if sinks and self.pose is not None and self.resolver.entry_lines(camera_id):   # even with nobody in view
            recorded += self._alert_unwashed(camera_id, frame, ts, {p.track_id for p in washers})
        if candidates:
            dets = self.ppe.detect(frame)
            matched = match_poses([p.box for p in candidates], poses)
            all_boxes = [p.box for p in people]
            for person, pose in zip(candidates, matched):
                parts = body_parts(pose, self.cfg.kp_conf) if pose is not None else None
                hand_pts = [hd.point for hd in parts.hands] if parts is not None else None
                pl = self.resolver.placement(camera_id, person.box, w, h, hand_points=hand_pts)
                requires = list(pl.requires)
                key = self._key(person.track_id)
                if person.track_id in at_basin and "gloves" in requires:
                    requires.remove("gloves")          # washing their hands: bare is right
                    self.tracker.reset_streak(key, "gloves")
                judged = [i for i in requires if i in self.detectable]
                others = [b for b in all_boxes if b is not person.box]
                a = assess_person(person.box, parts, dets, judged, self.cfg.min_person_px, others)
                for i in requires:
                    a.status.setdefault(i, UNKNOWN)   # required, but this model can't see it
                confirmed = self.tracker.update(key, a.status, ts)
                steady = self._steady(person.track_id, a.status, ts)
                self.wash.note_ppe(person.track_id, steady, ts)
                if confirmed:
                    zone = ", ".join(dict.fromkeys(pl.zone_for[i] for i in confirmed if i in pl.zone_for)) or None
                    snap = self._snapshot(frame, person.box, parts, a, confirmed, person.track_id, zone, ts)
                    v = self.store.record(camera_id=camera_id, track_id=person.track_id, zone=zone,
                                          items=confirmed, snapshot_jpeg=snap, now=ts)
                    recorded.append(v)
                    self.wash.note_violation(person.track_id, v.id, confirmed, ts)
                    self.log.warning("[%s] PPE violation #%d: track %s, %s, zone %s", self._camera_name(camera_id), v.id, person.track_id,
                                     ", ".join(_ITEM_TEXT.get(i, i) for i in confirmed), zone)
                live.append({
                    "track_id": person.track_id, "box": [round(v, 1) for v in person.box],
                    "zones": list(pl.zones), "requires": requires, "status": steady, "status_now": dict(a.status),
                    "at_basin": person.track_id in at_basin,
                    "hands": [{"side": s, "status": st} for s, st in a.hands],
                    "streak": {i: self.tracker.streak(key, i) for i in requires},
                    "pose": parts is not None,
                    "head": [round(v, 1) for v in parts.head] if parts and parts.head else None,
                    "hand_boxes": [[round(v, 1) for v in hd.box] for hd in parts.hands] if parts else [],
                })
        self.tracker.prune(ts)
        for tid in [t for t, (last, _) in self._recent.items() if ts - last > 60]:
            del self._recent[tid]
        with self._lock:
            self.checks_run += 1
            self.violations_logged += len(recorded)
            self.infer_ms = (time.perf_counter() - t0) * 1000
            self.live = {"ts": ts, "frame": {"width": w, "height": h}, "people": live}
            self.wash_in_view = {p.track_id for p in washers}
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
            "infer_ms": round(ms, 1), "live": live, "wash": self.wash_status(),
        }

    def _entry_status(self, wash_reason: str | None) -> dict:
        lines = [n for n, _ in self.resolver.entry_lines(self.camera_id)] if self.camera_id is not None else []
        reason = wash_reason if wash_reason is not None and lines else self.entry_reason(self.camera_id)
        return {"enabled": reason is None, "reason": reason, "lines": lines,
                "wash_within_s": self.cfg.entry_wash_s, "entries_seen": self.entries_seen}

    def wash_status(self) -> dict:
        """The hand-wash timer: on only with the pose model and a wash-basin zone on this camera."""
        with self._lock:
            in_view = set(self.wash_in_view)
        has_sink = self.camera_id is not None and bool(self.resolver.sinks(self.camera_id))
        has_way = (self.handoff is not None and self.camera_id is not None
                   and bool(self.resolver.ways(self.camera_id, "way_out") or self.resolver.ways(self.camera_id, "way_in")))
        if not self.enabled:
            reason = self.disabled_reason
        elif self.pose is None:
            reason = "the hand-wash timer needs the pose model, to find each person's hands"
        elif not has_sink:
            reason = "no wash basin zone on this camera - draw one on the Zones page"
        else:
            reason = None
        # People are listed on a camera with a basin, or with a way in / way out to another camera
        # (their tick comes with them from there, plan H2), as long as the checks and pose are on.
        follow = self.enabled and self.pose is not None and (has_sink or has_way)
        return {"enabled": reason is None, "reason": reason, "min_s": self.cfg.wash_min_s,
                "gap_s": self.cfg.wash_gap_s, "hands": self.wash.hands,
                "handover_s": self.wash.handover_s, "brief_s": self.wash.brief_s,
                "entry": self._entry_status(reason), "follow": follow, "basin": has_sink, "ways": has_way,
                "people": self.wash.snapshot(in_view=in_view) if follow else []}


__all__ = ["PPEMonitor", "WORN", "MISSING", "UNKNOWN"]
