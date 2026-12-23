"""Recognising the same person on another camera (plan docs/HANDWASH_TRACKING_PLAN.md H2, §2.2).

One `Handoff` is shared by every camera's hand-wash tracker. Pure logic - no camera or model.

* Someone last seen in a camera's `way_out` zone who then leaves the picture is put "on the way"
  (`left`), with their person label, their hand-wash tick and their shirt signature.
* Someone who first appears in another camera's `way_in` zone is matched with the people on the way
  (`match`). Two clues, used together:
  1. Time and route (the main clue): only people who left another camera at most `window_s` before
     they appeared are candidates. With one or two people walking at a time this usually leaves one.
  2. Looks: the shirt signature (appearance.py), compared as a whole - the light differs between
     cameras, so like-for-like places (as on one camera, §2.1f) don't exist here.
* People who arrive close together are assigned together (each person on the way used once, the
  assignment with the smallest total distance), so a pair can't both be matched to one person.
* Someone who appears in a way in while nobody is on the way yet is held for `WAIT_S`: the other
  camera often still sees them for a few seconds (`EARLY_S`).
* One person can't be on two cameras: if someone matched on another camera turns up again on the
  camera they "left" (the tracker had only lost them for a moment), the match is taken back
  (`take_back`), and that camera gives the newcomer their own label - and takes away the tick.
* A match is accepted only when it's clear: with one candidate, unless their looks are clearly
  different (`ONE_MAX_DIST`); with several, the best must be close enough (`MAX_DIST`) and clearly
  ahead of the next (`MARGIN`). Otherwise the decision waits for more looks (up to `WAIT_S` after
  they appeared, or until they leave), and is then "not sure" - never a guess.

Person labels (P1, P2, ...) come from here for every camera, so one person has one label everywhere.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass

WINDOW_S = 30.0      # longest walk from one camera's way out to another camera's way in
EARLY_S = 8.0        # may appear this much before the last sighting on the other camera: views that touch,
                     # and a tracker that holds a person a few seconds after they've gone (12-15 walk: 5 s)
MIN_LOOKS = 2        # clean looks before comparing (fewer if they leave first)
WAIT_S = 8.0         # not clear yet: keep looking this long after they appeared, then decide
ONE_MAX_DIST = 0.7   # the only candidate: accepted unless the looks are clearly different (was 0.9: on
                     # 21 Dec, with 3-4 people walking, 0.78 and 0.87 were accepted; the same person ran 0.50-0.55)
MAX_DIST = 0.7       # several candidates: the best must be at most this far ...
MARGIN = 0.15        # ... and this much closer than the next
NO_LOOK = 0.5        # the distance used when either has no look (time only)
NOBODY = 0.9         # assigning an arrival to nobody costs this much (more than any acceptable match)


@dataclass
class OnTheWay:
    camera_id: str
    label: str
    track_id: int
    left_at: float                  # last seen, in the way out
    look: object = None             # shirt signature, or None
    washed_at: float | None = None  # their tick, if still valid when they left
    washed_s: float = 0.0
    must_wash: bool = False         # came in and hadn't washed yet
    best_s: float = 0.0             # longest wash without a tick


@dataclass
class Decision:
    kind: str                       # "none" (nobody on the way), "wait", "match", "unknown" or "taken back"
    item: OnTheWay | None = None
    text: str = ""


@dataclass
class _Arrival:
    camera_id: str
    track_id: int
    first_seen: float
    look: object
    look_n: int


class Handoff:
    def __init__(self, window_s: float = WINDOW_S, names: dict[str, str] | None = None) -> None:
        self.window_s = max(1.0, float(window_s))
        self.names = dict(names or {})        # camera id -> name, for the dashboard and the log
        self._lock = threading.Lock()
        self._ways: list[OnTheWay] = []
        self._arrivals: dict[tuple[str, int], _Arrival] = {}
        self._next_label = 1
        self.matched = 0
        self.unsure = 0
        self.recent: list[dict] = []          # the latest decisions, for the API
        self.taken_back = 0
        self._matches: list[tuple[str, str, str, int, float]] = []   # (from camera, label, to camera, track, ts)
        self._take_back: dict[str, list[tuple[int, str, str]]] = {}  # to camera -> [(track, label, why)]

    def name(self, camera_id: str | None) -> str:
        return self.names.get(camera_id or "", camera_id or "?")

    def next_label(self) -> str:
        with self._lock:
            label = f"P{self._next_label}"
            self._next_label += 1
            return label

    # ------------------------------------------------------------- leaving
    def left(self, item: OnTheWay) -> None:
        """`item` left `item.camera_id` by its way out: on the way to another camera."""
        with self._lock:
            self._ways = [w for w in self._ways if not (w.camera_id == item.camera_id and w.label == item.label)]
            self._ways.append(item)

    def back(self, camera_id: str, label: str, ts: float | None = None) -> None:
        """They turned up again on the camera they left: not on the way any more - and whoever was
        matched to them on another camera meanwhile wasn't them."""
        ts = time.time() if ts is None else ts
        with self._lock:
            self._ways = [w for w in self._ways if not (w.camera_id == camera_id and w.label == label)]
            keep = []
            for m in self._matches:
                frm, lab, to, tid, at = m
                if frm == camera_id and lab == label and ts - at <= self.window_s + WAIT_S:
                    why = f"{label} was still on {self.name(camera_id)}"
                    self._take_back.setdefault(to, []).append((tid, label, why))
                    self.taken_back += 1
                    self.matched = max(0, self.matched - 1)
                    self._decide(Decision("taken back", None, f"#{tid} is not {label}: {why}"), to, tid, ts)
                else:
                    keep.append(m)
            self._matches = keep

    def taken_back_for(self, camera_id: str) -> list[tuple[int, str, str]]:
        """Matches on `camera_id` taken back since the last call: [(track, label, why)]."""
        with self._lock:
            return self._take_back.pop(camera_id, [])

    def on_the_way(self, now: float | None = None) -> list[dict]:
        now = time.time() if now is None else now
        with self._lock:
            self._expire(now)
            return [{"person": w.label, "from": w.camera_id, "from_name": self.name(w.camera_id),
                     "left_at": w.left_at, "washed_at": w.washed_at, "must_wash": w.must_wash}
                    for w in self._ways]

    def _expire(self, now: float) -> None:
        keep = self.window_s + WAIT_S + 5.0
        self._ways = [w for w in self._ways if now - w.left_at <= keep]
        self._matches = [m for m in self._matches if now - m[4] <= keep]
        self._arrivals = {k: a for k, a in self._arrivals.items() if now - a.first_seen <= keep}

    # ------------------------------------------------------------ arriving
    def _fits(self, a: _Arrival, w: OnTheWay) -> bool:
        return w.camera_id != a.camera_id and -EARLY_S <= a.first_seen - w.left_at <= self.window_s

    @staticmethod
    def _dist(a: _Arrival, w: OnTheWay) -> float:
        if a.look is None or w.look is None:
            return NO_LOOK
        from .appearance import distance
        return float(distance(a.look, w.look))

    def match(self, camera_id: str, track_id: int, first_seen: float, look, look_n: int, ts: float,
              leaving: bool = False) -> Decision:
        """Who is this person, who first appeared in `camera_id`'s way in at `first_seen`?"""
        with self._lock:
            self._expire(ts)
            me = _Arrival(camera_id, track_id, first_seen, look, look_n)
            mine = [w for w in self._ways if self._fits(me, w)]
            waiting = not leaving and ts - first_seen < WAIT_S
            if not mine:
                self._arrivals.pop((camera_id, track_id), None)
                # Nobody on the way yet - but the other camera may still be holding them (views that
                # touch): keep looking for `WAIT_S` before deciding they came from somewhere else.
                return Decision("wait", text="nobody on the way yet") if waiting else Decision("none")
            self._arrivals[(camera_id, track_id)] = me
            if look_n < MIN_LOOKS and waiting:
                return Decision("wait")
            assigned = self._assign()
            d = {id(w): self._dist(me, w) for w in mine}
            listed = ", ".join(f"{w.label} from {self.name(w.camera_id)} {d[id(w)]:.2f} "
                               f"after {max(0.0, first_seen - w.left_at):.0f} s"
                               for w in sorted(mine, key=lambda w: d[id(w)])[:4])
            best = assigned.get((camera_id, track_id))
            if best is not None:
                others = [d[id(w)] for w in mine if w is not best
                          and not any(v is w for k, v in assigned.items() if k != (camera_id, track_id))]
                db = d[id(best)]
                if len(mine) == 1 and db <= ONE_MAX_DIST:
                    ok, why = True, "the only one on the way"
                elif db <= MAX_DIST and all(o - db >= MARGIN for o in others):
                    ok, why = True, "clearly the closest"
                else:
                    ok, why = False, ""
                if ok:
                    self._ways.remove(best)
                    del self._arrivals[(camera_id, track_id)]
                    self.matched += 1
                    self._matches.append((best.camera_id, best.label, camera_id, track_id, ts))
                    how = "" if look is not None and best.look is not None else ", by time only (no clear look)"
                    return self._decide(Decision("match", best, f"came from {self.name(best.camera_id)} as "
                                                 f"{best.label} ({why}: {listed}{how})"), camera_id, track_id, ts)
            if waiting:
                return Decision("wait", text=f"on the way: {listed}")
            del self._arrivals[(camera_id, track_id)]
            self.unsure += 1
            text = (f"not sure who came from {self.name(mine[0].camera_id)}" if len({w.camera_id for w in mine}) == 1
                    else "not sure who came from another camera") + f" ({listed})"
            return self._decide(Decision("unknown", None, text), camera_id, track_id, ts)

    def _decide(self, dec: Decision, camera_id: str, track_id: int, ts: float) -> Decision:
        self.recent.append({"ts": ts, "camera_id": camera_id, "camera": self.name(camera_id), "track_id": track_id,
                            "kind": dec.kind, "person": dec.item.label if dec.item else None, "text": dec.text})
        del self.recent[:-30]
        return dec

    def _assign(self) -> dict[tuple[str, int], OnTheWay]:
        """Every arrival waiting for a decision, assigned together to the people on the way: each
        person used once, the smallest total distance (being nobody costs `NOBODY`). Lock held."""
        arrivals = list(self._arrivals.values())[-4:]          # at most a few at once: try them all
        ways = self._ways[-6:]
        options = [[(self._dist(a, w), w) for w in ways if self._fits(a, w)] for a in arrivals]
        best_cost, best_pick = float("inf"), []

        def walk(i: int, used: set, cost: float, pick: list) -> None:
            nonlocal best_cost, best_pick
            if cost >= best_cost:
                return
            if i == len(arrivals):
                best_cost, best_pick = cost, list(pick)
                return
            for dist, w in options[i]:
                if id(w) not in used:
                    walk(i + 1, used | {id(w)}, cost + dist, pick + [w])
            walk(i + 1, used, cost + NOBODY, pick + [None])

        walk(0, set(), 0.0, [])
        return {(a.camera_id, a.track_id): w for a, w in zip(arrivals, best_pick) if w is not None}

    def status(self, now: float | None = None) -> dict:
        return {"window_s": self.window_s, "on_the_way": self.on_the_way(now), "matched": self.matched,
                "unsure": self.unsure, "taken_back": self.taken_back, "recent": list(reversed(self.recent[-10:]))}
