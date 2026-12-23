"""The hand-wash timer (plan docs/HANDWASH_TRACKING_PLAN.md §2.1). Pure logic - no camera or model.

The PPE monitor calls `update()` once per check (about once a second) for every tracked person on a
camera that has a wash-basin (`sink`) zone, with how many of their hands the pose model placed inside
the basin. While the hand rule (`hands`) holds, that person's wash timer runs:

* `visible` (default): every hand the pose model found is inside the basin, and there is at least
  one. A camera beside the basin often sees only the near hand (the far one is behind it), so a
  hidden hand doesn't stop the timer - but a visible hand somewhere else (holding a phone) does.
* `2`: both hands found and inside. Strict; needs a camera facing the person.
* `1`: at least one hand inside, wherever the other one is.

A gap of up
to `gap_s` (a hand leaving to reach the soap, or one check where the pose model missed a wrist) keeps
the timer going; a longer gap ends that wash, and the next one starts again from 0.

When one wash reaches `min_s`, the person is ticked as washed, with the time. A wash that ends before
`min_s` is remembered as "too short" with its length (the longest one, if there were several).

Records are kept per camera track id for `keep_s` after the person was last seen, so the dashboard can
list people who have left and, later (plan H2), the record can be handed to the next camera. Track
ids are the tracker's: if the tracker swaps two people's ids, their wash ticks swap too (plan §3).

Carry-over: the tracker sometimes gives a person a new number mid-visit, for example when they lean
over the basin and it loses them for a moment. So when a new number appears where a number with wash
time was last seen (box centres within `HANDOVER_DIST` of the frame) no more than `handover_s` ago,
and that number isn't in view any more, the new number takes over its record: wash time, tick and
all. A wash in progress carries on if the break, switch included, is under `gap_s + handover_s`. A
number last seen at the left or right edge of the picture is never handed over: that person most
likely walked out, and whoever walks in next isn't them.

Brief tracks: a number seen for less than `brief_s` with no wash time (someone walking past, a half-
hidden person in a doorway flickering in and out) isn't listed by `snapshot()`.

Entry line (plan §2.1b): `enter()` marks a person who crossed a camera's entry line inwards. Each
entry needs a new wash: an earlier tick is put aside and the person "must wash" (`must_wash`)
until a wash after the entry ticks them. If none does within `entry_s`, `due()` hands them to the
monitor for a `hand_wash` alert, once (`no_wash` from then on). Walking back out over the line
(`exit()`) before then means no alert, and stepping back in within `REENTRY_S` is the same visit.
If the person is out of view at the deadline but a number first seen after the entry has washed
since, that wash counts for them (the tracker most likely renumbered them).

Coming back (plan §2.1c): the tracker forgets someone who leaves the picture, so they come back
under a new number. Each record keeps a running colour signature of the person's shirt
(appearance.py). Once a new number has `REID_MIN_LOOKS` clean looks, it is compared with everyone
who has left (within `reid_window_s`); if one is within `REID_MAX_DIST` and clearly closer than the
next (`REID_MARGIN`), the new number is that person back: it takes over their record, their person
label (P1, P2, ...) and their tick. A tick lasts `valid_s` (0: until the next entry over the line),
so a person who washed, went out and came back in within it is shown as already washed and isn't
asked to wash again. Labels are only given once that comparison is done, so a returning person
never gets a second label; someone who leaves before it is done gets one then.

Entry by appearance (`appear_entries`, plan §2.1d): where the doorway is hidden (a door panel in
front of it), people are first seen already inside, so a line never sees them cross. Then every
new person who isn't recognised as someone coming back counts as having come in, at the moment
they first appeared - except in the first `STARTUP_GRACE_S` after the app starts (people already
inside then didn't just come in).

Adding up (`join_s`): a break longer than `gap_s` but no longer than `join_s` pauses the wash
instead of ending it, so washing, reaching for the tap and washing again adds up. A longer break
starts again from 0.

Each record also keeps the person's latest PPE result per item and their violations
(`note_ppe`, `note_violation`), so the dashboard can show one row per person for the day.

Other cameras (plan H2, `cross`, a shared handoff.Handoff): someone last seen in a `way_out` zone
who leaves the picture is put "on the way", with their label and tick. Someone who first appears in
a `way_in` zone (within `ARRIVE_S`) is matched with the people on the way from other cameras before
anything else; matched, they carry on as that person - their label, and their tick if it's still
valid - and if they were on this camera before, their record here is joined in. Not sure who: a new
label, marked as not sure. Nobody on the way: as usual (coming back, or a new person). Labels come
from the handoff, so they're the same on every camera.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field

NOT_WASHED, WASHING, TOO_SHORT, WASHED = "not_washed", "washing", "too_short", "washed"
MUST_WASH, NO_WASH = "must_wash", "no_wash"   # came in over an entry line: not washed yet / alerted
REENTRY_S = 10.0      # back in over the line this soon after stepping out: the same visit
HAND_RULES = ("visible", "1", "2")
HANDOVER_DIST = 0.2   # how far apart (fraction of the frame) the old and new box centres may be
REID_MIN_LOOKS = 3    # clean shirt looks before a new number is compared with people who left
REID_MAX_DIST = 0.6   # same person: measured 0.37-0.48 from 3 looks; different people 0.77-0.91
REID_MARGIN = 0.15    # the best match must beat the next one by this, or nobody is chosen
REID_GIVE_UP_S = 20.0 # no clean look this long after appearing: treat as a new person
LOOK_CAP = 50         # the running signature weighs at most this many looks
STARTUP_GRACE_S = 15.0  # appear_entries: people seen this soon after the start were already inside
EDGE_HANDOVER_DIST = 0.1  # at the picture's edge (the doorway) a hand-over must be this close
PENDING_HANDOVER_S = 4.0  # someone who must wash and vanished this recently passes the duty on, at any distance
REID_SAME_DIST = 0.5      # people who left and look this alike are one person seen on several visits
# Compare like with like (plan §2.1f): light differs across the picture (daylight at the door, warm
# light at the basin), so the same shirt measured 0.83-0.89 apart door-to-basin but 0.19-0.39
# door-to-door on the 14 Dec test. Each look is kept with where it was taken, and a new person's
# looks are compared with the earlier person's looks from about the same place.
PLACE_DX, PLACE_DY = 0.15, 0.2   # "about the same place": box centres this close (fractions of the frame)
PLACE_LOOKS = 40                 # looks kept per person, with their place
REID_MAX_DIST_PLACE = 0.5        # same place: same person 0.19-0.39 on the 14 Dec test
EDGE = 0.02           # a box this close to the left/right edge is someone leaving the picture
ARRIVE_S = 3.0        # first seen in a way in zone within this long of appearing: arrived from another camera
SPLIT_LOOKS = 3       # looks after taking over a record before checking it's the same person
SPLIT_DIST = 0.7      # ... and further apart than this (any-place scale) from the record's own looks: split off
SPLIT_WITHIN_S = 30.0 # checked only this long after taking over
TIE_DIST = 0.05       # two lost people this close to equally near a new number: too close to call
HANDOUT_S = 2.0       # gone this long from a way out before being passed on: the tracker drops people for a
                      # moment (at the basin, next to camera 1's bottom-edge way out, 15 Dec) and renumbers them


def hand_rule(raw) -> str:
    v = str(raw or "visible").strip().lower()
    return v if v in HAND_RULES else "visible"


def washing(rule: str, hands_in_sink: int, hands_seen: int) -> bool:
    if rule == "2":
        return hands_in_sink >= 2
    if rule == "1":
        return hands_in_sink >= 1
    return hands_in_sink >= 1 and hands_in_sink == hands_seen


@dataclass
class WashRecord:
    track_id: int
    first_seen: float
    last_seen: float
    hands_seen: int = 0               # hands the pose model found at the last check
    hands_in_sink: int = 0            # of those, inside a basin zone
    session_start: float | None = None  # current wash: first in-basin check
    session_s: float = 0.0            # current wash: time so far
    last_in_sink: float | None = None
    best_s: float = 0.0               # longest wash so far (for "too short")
    washed_at: float | None = None    # when the timer first reached min_s
    washed_s: float = 0.0             # length of that wash (keeps growing while it goes on)
    box: tuple | None = None          # last box, as 0-1 fractions of the frame (x1, y1, x2, y2)
    was: list = field(default_factory=list)  # earlier numbers this record was carried over from
    entered_at: float | None = None   # crossed an entry line inwards (this visit)
    entry_line: str | None = None
    entry_frame: object = field(default=None, repr=False)   # the frame at the line, for the alert photo
    entry_box: tuple | None = None    # their pixel box in that frame
    exited_at: float | None = None    # walked back out over the line
    went_out_at: float | None = None  # crossed the line outwards (even before any entry was known)
    alerted_at: float | None = None   # the hand_wash alert for this visit was raised
    washed_by: int | None = None      # the wash that counted was under this (later) number
    prev_washed_at: float | None = None  # a tick from before this visit
    label: str | None = None          # stable person label (P1, P2, ...), kept across visits
    look: object = field(default=None, repr=False)   # running shirt-colour signature (appearance.py)
    look_n: int = 0
    looks: list = field(default_factory=list, repr=False)   # [((x, y), signature)] where each was taken
    reid_done: bool = False           # compared with people who left (or gave up): label can be given
    reid_waiting: bool = False        # two people who left matched about equally: collecting more looks
    returned_at: float | None = None  # recognised as someone coming back, at this time
    visit_start: float | None = None  # this visit began (first seen under this number, or came back)
    prev_best_s: float = 0.0          # longest wash on an earlier visit that didn't earn a tick
    ppe: dict = field(default_factory=dict)        # item -> latest (steady) PPE result
    ppe_at: float | None = None
    violations: list = field(default_factory=list)  # [(violation id, [items], ts)]
    way_in: bool = False              # appeared in a way in zone: maybe someone from another camera
    at_way_out: bool = False          # last seen in a way out zone
    handed_out_at: float | None = None  # put on the way to another camera
    handoff: str | None = None        # "matched" (came from another camera) or "unsure"
    handoff_note: str | None = None
    came_from: str | None = None      # the camera they came from
    came_left_at: float | None = None  # when they left it
    washed_where: str | None = None   # the camera their tick was earned on, if not this one
    pre_arrive: tuple | None = None   # (washed_at, washed_s, washed_where, prev_best_s) before a match from
                                      # another camera carried a tick in - to undo it if taken back
    taken_at: float | None = None     # took over another number's record at this time ...
    before: object = field(default=None, repr=False)    # ... a copy of that record as it was
    new_looks: list = field(default_factory=list, repr=False)   # looks since taking over


class WashTracker:
    def __init__(self, min_s: float = 10.0, gap_s: float = 2.5, hands: str = "visible", keep_s: float = 3600.0,
                 handover_s: float = 3.0, brief_s: float = 2.0, entry_s: float = 60.0,
                 valid_s: float = 3600.0, reid: bool = True, reid_window_s: float | None = None,
                 join_s: float = 8.0) -> None:
        self.min_s, self.gap_s, self.keep_s = float(min_s), float(gap_s), float(keep_s)
        self.handover_s, self.brief_s = max(0.0, float(handover_s)), max(0.0, float(brief_s))
        self.entry_s = max(0.0, float(entry_s))
        self.valid_s = max(0.0, float(valid_s))
        self.reid = bool(reid)
        self.reid_window_s = float(keep_s if reid_window_s is None else reid_window_s)
        self._next_label = 1
        self.join_s = max(float(join_s), self.gap_s)
        self.appear_entries = False   # set by the monitor: count new people as coming in (§2.1d)
        self.appear_name = "appeared"
        self.first_ts: float | None = None
        self.joined = 0               # earlier visits found to be the same person and joined
        self._decisions: list[str] = []   # re-ID decisions, for the log (take_decisions)
        self.hands = hand_rule(hands)
        self.cross = None             # a shared handoff.Handoff, for other cameras (plan H2)
        self.camera_id: str | None = None
        self._recs: dict[int, WashRecord] = {}
        self._lock = threading.Lock()
        self.last_ts: float | None = None

    def update(self, track_id: int, ts: float, hands_in_sink: int, hands_seen: int,
               box: tuple | None = None, in_view=(), look=None, way_in: bool = False,
               way_out: bool = False) -> WashRecord:
        """One check for one person. `box` is their box as 0-1 fractions of the frame and `in_view`
        every number in view at this check (both for carry-over); `look` a shirt signature from this
        frame, or None if there was no clean look (both for recognising people who come back).
        `way_in` / `way_out`: their feet are in a way in / way out zone (other cameras, plan H2)."""
        in_view = set(in_view)
        with self._lock:
            r = self._recs.get(track_id)
            gap = self.gap_s
            if r is None:
                r = self._take_over(track_id, ts, box, in_view)
                if r is not None:
                    gap = self.gap_s + self.handover_s
                else:
                    r = self._recs[track_id] = WashRecord(track_id=track_id, first_seen=ts, last_seen=ts,
                                                          visit_start=ts)
            if look is not None:
                self._add_look(r, look, box)
                if r.before is not None:
                    r = self._check_take_over(r, look, box, ts)
            if way_in and ts - r.first_seen <= ARRIVE_S:
                r.way_in = True
            r.at_way_out = way_out
            if r.handed_out_at is not None:              # back in view: not on the way after all
                r.handed_out_at = None
                if self.cross is not None and r.label is not None:
                    self.cross.back(self.camera_id, r.label, ts)
            if not r.reid_done:
                r = self._recognise(r, ts, in_view)
            r.last_seen, r.hands_seen, r.hands_in_sink = ts, hands_seen, hands_in_sink
            if box is not None:
                r.box = tuple(box)
            self.last_ts = ts if self.last_ts is None else max(self.last_ts, ts)
            if self.first_ts is None:
                self.first_ts = ts
            if washing(self.hands, hands_in_sink, hands_seen):
                if r.last_in_sink is not None and ts - r.last_in_sink <= gap:
                    r.session_s += ts - r.last_in_sink
                elif r.last_in_sink is not None and ts - r.last_in_sink <= max(self.join_s, gap):
                    pass                         # back after a short break: carry on, the break not counted
                else:
                    r.session_start, r.session_s = ts, 0.0
                r.last_in_sink = ts
                r.best_s = max(r.best_s, r.session_s)
                if r.washed_at is None and r.session_s >= self.min_s:
                    r.washed_at = ts
                if r.washed_at is not None and r.session_start is not None and r.session_start <= r.washed_at:
                    r.washed_s = r.session_s   # the wash that earned the tick is still going
            if r.label is None and r.reid_done and not self.brief(r):
                r.label = self._new_label()
            return r

    def _new_label(self) -> str:
        if self.cross is not None:
            return self.cross.next_label()          # one numbering for every camera
        label = f"P{self._next_label}"
        self._next_label += 1
        return label

    # ------------------------------------------------------- coming back
    @staticmethod
    def _add_look(r: WashRecord, look, box=None) -> None:
        import numpy as np
        look = np.asarray(look, np.float32)
        n = min(r.look_n, LOOK_CAP - 1)
        r.look = look.copy() if r.look is None else (r.look * n + look) / (n + 1)
        r.look_n += 1
        if box is not None:
            r.looks.append((((box[0] + box[2]) / 2, (box[1] + box[3]) / 2), look))
            del r.looks[:-PLACE_LOOKS]

    @staticmethod
    def _compare(r: WashRecord, c: WashRecord) -> tuple[float, bool]:
        """How far apart two people look, on the any-place scale (a match is REID_MAX_DIST or
        less), and whether any of it came from looks in the same places.

        Each of `r`'s looks is scored against `c`: where `c` was seen about there, the closest of
        those looks (scaled up, as same-place distances run lower); where `c` was never seen there,
        the closest of all `c`'s looks - usually far, as the light differs, so a person seen in
        more of the same places and matching there beats one who wasn't (plan §2.1g). The middle
        score is the answer. Without places: their overall signatures."""
        return WashTracker._compare_looks(r.looks, c.looks, r.look, c.look)

    @staticmethod
    def _compare_looks(r_looks, c_looks, r_look=None, c_look=None) -> tuple[float, bool]:
        from .appearance import distance
        if not r_looks or not c_looks:
            return distance(r_look, c_look), False
        ds, same = [], False
        for (x, y), sig in r_looks:
            near = [s2 for (x2, y2), s2 in c_looks if abs(x - x2) <= PLACE_DX and abs(y - y2) <= PLACE_DY]
            if near:
                same = True
                ds.append(min(distance(sig, s2) for s2 in near) * REID_MAX_DIST / REID_MAX_DIST_PLACE)
            else:
                ds.append(min(distance(sig, s2) for _, s2 in c_looks))
        ds.sort()
        return ds[len(ds) // 2], same

    def _appeared(self, r: WashRecord) -> None:
        """Entry by appearance: a new person counts as having come in when they first appeared."""
        if (self.appear_entries and r.entered_at is None and r.went_out_at is None and self.first_ts is not None
                and r.first_seen - self.first_ts >= STARTUP_GRACE_S):
            r.entered_at, r.entry_line, r.exited_at, r.alerted_at = r.first_seen, self.appear_name, None, None

    def _recognise(self, r: WashRecord, ts: float, in_view: set, leaving: bool = False) -> WashRecord:
        """Compare a new number with people who have left; return the record to carry on with.
        `leaving`: they've left the picture before being compared - decide now with the looks they
        have (a walk-through gets 1-2), and don't count them as having come in."""
        if self.cross is not None and r.way_in and r.handoff is None:
            dec = self.cross.match(self.camera_id, r.track_id, r.first_seen, r.look, r.look_n, ts, leaving)
            if dec.kind == "wait":
                return r
            if dec.kind == "match":
                self._note(r, dec.text)
                return self._arrive(r, dec.item, ts, in_view)
            if dec.kind == "unknown":
                r.handoff, r.handoff_note = "unsure", dec.text
                self._note(r, dec.text + ": a new label")
                return self._settle(r, leaving)
            # nobody on the way from another camera: as usual
        if not self.reid:
            r.reid_done = True
            self._appeared(r)
            return r
        if r.look_n < (1 if leaving else REID_MIN_LOOKS):
            if not leaving and ts - r.first_seen >= REID_GIVE_UP_S:
                r.reid_done = True             # never seen clearly: a new person
                self._appeared(r)
                self._note(r, f"not seen clearly in {REID_GIVE_UP_S:g} s: a new person")
            return r
        scored = []
        for c in self._recs.values():
            if (c is r or c.track_id in in_view or c.look is None
                    or c.label is None or c.last_seen >= r.first_seen or ts - c.last_seen > self.reid_window_s):
                continue
            scored.append((self._compare(r, c)[0], c))
        if not scored:
            self._note(r, "nobody who left to compare with: a new person")
            return self._settle(r, leaving)
        scored.sort(key=lambda x: x[0])
        best_d, best = scored[0]
        dists = ", ".join(f"{c.label} {d:.2f}" for d, c in scored[:4]) + " on the any-place scale"
        if best_d > REID_MAX_DIST:
            self._note(r, f"nobody close enough ({dists}; a match needs {REID_MAX_DIST:g} or less): a new person")
            return self._settle(r, leaving)
        # Anyone within the margin is a rival, even just over the limit (15 Dec: P3 0.59 won over
        # P2 0.60, as 0.60 was over 0.6 - a tie, taken as a clear match, and wrong).
        close = [c for d, c in scored if d - best_d < REID_MARGIN]
        if len(close) > 1:
            keep = self._one_person(close)
            if keep is None:
                if not leaving and ts - r.first_seen < REID_GIVE_UP_S:
                    # Not sure yet (plan §2.1g): keep looking. More looks - often in places only one
                    # of them was seen before, like the basin - usually settle it. Decided at the
                    # latest REID_GIVE_UP_S after they appeared, or when they leave.
                    if not r.reid_waiting:
                        self._note(r, f"two people match about equally ({dists}): waiting for more looks")
                    r.reid_waiting = True
                    return r
                self._note(r, f"two different people still match about equally ({dists}): a new person")
                return self._settle(r, leaving)
            self._note(r, f"{', '.join(c.label for c in close if c is not keep)} joined into {keep.label} "
                          f"(the same person on earlier visits)")
            best = keep
        self._note(r, f"recognised as {best.label} coming back ({dists})")
        self._settle(r, leaving)
        return self._merge(best, r, ts)

    def _arrive(self, r: WashRecord, item, ts: float, in_view: set) -> WashRecord:
        """`r` is `item` from another camera: carry on as them. Lock held."""
        old = next((c for c in self._recs.values() if c is not r and c.label == item.label
                    and c.track_id not in in_view), None)
        if old is not None:                           # was on this camera before: join that record in
            r.look = r.look if r.look is not None else old.look
            if r.look is None:
                r.look_n = 0
            r = self._merge(old, r, ts) if r.look is not None and old.look is not None else self._carry(old, r)
        r.label = item.label
        r.handoff, r.came_from, r.came_left_at = "matched", item.camera_id, item.left_at
        r.handoff_note = None
        r.reid_done, r.reid_waiting = True, False
        r.pre_arrive = (r.washed_at, r.washed_s, r.washed_where, r.prev_best_s)
        if item.washed_at is not None and self._valid(item.washed_at, ts) and (
                r.washed_at is None or item.washed_at > r.washed_at):
            r.washed_at, r.washed_s, r.washed_where = item.washed_at, item.washed_s, item.camera_id
        elif r.washed_at is None:
            r.prev_best_s = max(r.prev_best_s, item.best_s)
        return r

    def _carry(self, old: WashRecord, new: WashRecord) -> WashRecord:
        """`_merge` for records without a look to average: `new` takes over `old`. Lock held."""
        del self._recs[old.track_id]
        new.was = old.was + [old.track_id] + new.was
        new.violations = old.violations + new.violations
        new.first_seen = min(new.first_seen, old.first_seen)
        if new.washed_at is None and old.washed_at is not None:
            new.washed_at, new.washed_s, new.washed_where = old.washed_at, old.washed_s, old.washed_where
        return new

    def _settle(self, r: WashRecord, leaving: bool) -> WashRecord:
        """The comparison is decided: a label can be given, and (unless they've already left) a new
        person who appeared inside has come in."""
        r.reid_done, r.reid_waiting = True, False
        if not leaving:
            self._appeared(r)
        return r

    def _note(self, r: WashRecord, text: str) -> None:
        self._decisions.append(f"#{r.track_id} after {r.look_n} looks: {text}")
        del self._decisions[:-50]

    def take_decisions(self) -> list[str]:
        """Re-ID decisions since the last call (the monitor logs them)."""
        with self._lock:
            out, self._decisions = self._decisions, []
            return out

    def _one_person(self, close: list) -> WashRecord | None:
        """Several people who left match about equally. If they all look alike and were never in the
        picture at the same time, they're one person seen on several visits (a walk-through that got
        its own label): join them into one record and return it. Otherwise None. Lock held."""
        for i, a in enumerate(close):
            for b in close[i + 1:]:
                if self._compare(a, b)[0] > REID_SAME_DIST:
                    return None
                if a.first_seen <= b.last_seen and b.first_seen <= a.last_seen:
                    return None                # seen at the same time: two people
        keep = max(close, key=lambda c: (self._valid(c.washed_at, c.last_seen), c.last_seen))
        for c in close:
            if c is not keep:
                self._join(keep, c)
        return keep

    def _join(self, keep: WashRecord, other: WashRecord) -> None:
        """`other` was `keep` on an earlier visit: fold it in (labels: `keep`'s stays). Lock held."""
        del self._recs[other.track_id]
        n_k, n_o = min(keep.look_n, LOOK_CAP), min(other.look_n, LOOK_CAP)
        keep.look = (keep.look * n_k + other.look * n_o) / (n_k + n_o)
        keep.look_n += other.look_n
        keep.looks = (other.looks + keep.looks)[-PLACE_LOOKS:]
        keep.was = sorted(set(other.was + [other.track_id] + keep.was))
        keep.first_seen = min(keep.first_seen, other.first_seen)
        keep.violations = sorted(other.violations + keep.violations, key=lambda v: v[2])
        keep.ppe = {**other.ppe, **keep.ppe} if (keep.ppe_at or 0) >= (other.ppe_at or 0) else {**keep.ppe, **other.ppe}
        keep.ppe_at = max(keep.ppe_at or 0, other.ppe_at or 0) or None
        if keep.washed_at is None and other.washed_at is not None and (other.washed_at > (keep.entered_at or 0)):
            keep.washed_at, keep.washed_s = other.washed_at, other.washed_s
        keep.prev_best_s = max(keep.prev_best_s, other.prev_best_s, other.best_s if other.washed_at is None else 0)
        self.joined += 1

    def _valid(self, washed_at: float | None, now: float) -> bool:
        return washed_at is not None and (self.valid_s <= 0 or now - washed_at <= self.valid_s)

    def _merge(self, old: WashRecord, new: WashRecord, ts: float) -> WashRecord:
        """`new` is `old` come back: carry on as `old` (label, look, tick) under the new number, with
        this visit's state (position, wash in progress, entry) from `new`. Lock held."""
        del self._recs[old.track_id]
        self._recs.pop(new.track_id, None)
        n_old, n_new = min(old.look_n, LOOK_CAP), new.look_n
        old.look = (old.look * n_old + new.look * n_new) / (n_old + n_new)
        old.look_n += new.look_n
        old.looks = (old.looks + new.looks)[-PLACE_LOOKS:]
        old.was = old.was + [old.track_id] + new.was
        old.ppe.update(new.ppe)
        old.ppe_at = new.ppe_at or old.ppe_at
        old.violations = old.violations + new.violations
        old.track_id, old.returned_at, old.visit_start = new.track_id, ts, new.visit_start
        old.box, old.last_seen = new.box, new.last_seen
        old.hands_seen, old.hands_in_sink = new.hands_seen, new.hands_in_sink
        old.session_start, old.session_s, old.last_in_sink = new.session_start, new.session_s, new.last_in_sink
        if old.washed_at is None:
            old.prev_best_s = max(old.prev_best_s, old.best_s)
        old.best_s = new.best_s
        old.entered_at, old.entry_line, old.exited_at = new.entered_at, new.entry_line, new.exited_at
        old.entry_frame, old.entry_box, old.alerted_at = new.entry_frame, new.entry_box, new.alerted_at
        if new.washed_at is not None:                       # washed already under the new number
            old.prev_washed_at = old.washed_at
            old.washed_at, old.washed_s, old.washed_by = new.washed_at, new.washed_s, new.washed_by
        elif not self._valid(old.washed_at, ts) or (self.valid_s <= 0 and new.entered_at is not None):
            if old.washed_at is not None:
                old.prev_washed_at = old.washed_at     # their tick has run out: wash again
                old.prev_best_s = max(old.prev_best_s, old.washed_s)
            old.washed_at, old.washed_s, old.washed_by = None, 0.0, None
        if old.washed_at is not None:
            old.entry_frame = None
        old.reid_done = True
        self._recs[old.track_id] = old
        return old

    def _take_over(self, track_id: int, ts: float, box, in_view: set) -> WashRecord | None:
        """The record a new number carries on from, moved to that number - or None. Lock held.

        Two kinds: (1) someone with wash time, a tick or a duty to wash, last seen within
        `handover_s` close to where the new number is (not at the picture's edge, where they may
        have walked out - there only a duty to wash passes, right at that spot); (2) someone who
        came in, must still wash and hasn't gone out, last seen within `PENDING_HANDOVER_S`
        anywhere: people don't vanish inside the kitchen, the tracker lost them (walking past the
        door panel on the way in, 14 Dec, plan §2.1h). Only a duty to wash passes in (2), so a
        wrong guess can't let anyone skip washing."""
        if box is None or self.handover_s <= 0:
            return None
        cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        near, near_d, far, far_d = None, HANDOVER_DIST, None, float("inf")
        near_all, far_all = [], []
        for r in self._recs.values():
            if r.track_id in in_view or r.box is None:
                continue
            gone = ts - r.last_seen
            pending = self._pending(r) and r.went_out_at is None
            d = ((cx - (r.box[0] + r.box[2]) / 2) ** 2 + (cy - (r.box[1] + r.box[3]) / 2) ** 2) ** 0.5
            if 0 < gone <= self.handover_s and (r.washed_at is not None or r.best_s > 0 or pending):
                at_edge = r.box[0] <= EDGE or r.box[2] >= 1 - EDGE
                if not (at_edge and (d > EDGE_HANDOVER_DIST or not pending)) and d <= HANDOVER_DIST:
                    near_all.append(d)
                    if d <= near_d:
                        near, near_d = r, d
            if pending and 0 < gone <= max(self.handover_s, PENDING_HANDOVER_S):
                far_all.append(r)
                if d < far_d:
                    far, far_d = r, d
        # A crowd (21 Dec: 3-4 people at the basin): two lost people about as near, or another newcomer
        # in view for the far kind - too close to call, so the new number starts as itself.
        if near is not None and sum(1 for d in near_all if d - near_d < TIE_DIST) > 1:
            near = None
        newcomers = [o for t, o in self._recs.items() if t in in_view and t != track_id
                     and far is not None and o.first_seen >= far.last_seen]
        if far is not None and (len(far_all) > 1 or newcomers):
            far = None
        best = near or far
        if best is None:
            return None
        if len(best.looks) >= 2:                     # check it's them once the new number has a few looks
            import copy
            snap = copy.copy(best)
            snap.was, snap.looks, snap.violations = list(best.was), list(best.looks), list(best.violations)
            snap.ppe, snap.before, snap.new_looks = dict(best.ppe), None, []
            best.before, best.taken_at, best.new_looks = snap, ts, []
        del self._recs[best.track_id]
        best.was.append(best.track_id)
        best.track_id = track_id
        self._recs[track_id] = best
        return best

    def _check_take_over(self, r: WashRecord, look, box, ts: float) -> WashRecord:
        """A new number that took over a lost person's record: once it has `SPLIT_LOOKS` looks, check
        they look like that person. If not (21 Dec: a woman's record went to a man beside her at the
        basin, and then a third person was "recognised" as the mix), split it off: the lost person's
        record goes back as it was, and the new number starts as itself (and is compared with
        people who left, as usual). Lock held."""
        old = r.before
        if ts - (r.taken_at or ts) > SPLIT_WITHIN_S:
            r.before, r.new_looks = None, []
            return r
        place = ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2) if box is not None else (0.5, 0.5)
        import numpy as np
        r.new_looks.append((place, np.asarray(look, np.float32)))
        if len(r.new_looks) < SPLIT_LOOKS:
            return r
        d, _ = self._compare_looks(r.new_looks, old.looks, None, old.look)
        if d <= SPLIT_DIST:
            r.before, r.new_looks = None, []                 # it's them
            return r
        new = WashRecord(track_id=r.track_id, first_seen=r.taken_at, last_seen=r.last_seen, visit_start=r.taken_at)
        new.box, new.hands_seen, new.hands_in_sink = r.box, r.hands_seen, r.hands_in_sink
        new.looks = list(r.new_looks)
        new.look = np.mean([s for _, s in r.new_looks], axis=0).astype(np.float32)
        new.look_n = len(r.new_looks)
        new.ppe, new.ppe_at = dict(r.ppe), r.ppe_at
        new.violations = [v for v in r.violations if v not in old.violations]
        if r.session_start is not None and r.session_start >= r.taken_at:   # a wash since: theirs
            new.session_start, new.session_s, new.last_in_sink = r.session_start, r.session_s, r.last_in_sink
            new.best_s = r.session_s
            if r.washed_at is not None and r.washed_at >= r.taken_at:
                new.washed_at, new.washed_s = r.washed_at, r.washed_s
        self._recs[r.track_id] = new
        self._recs[old.track_id] = old                       # the lost person, as they were
        self._note(new, f"looks unlike {old.label or '#%d' % old.track_id} whose record it took over "
                        f"({d:.2f}): a different person, split off")
        return new

    def brief(self, r: WashRecord) -> bool:
        """Seen only for a moment and no wash time: not worth listing."""
        return (r.label is None and r.washed_at is None and r.best_s <= 0 and r.entered_at is None
                and r.last_seen - r.first_seen < self.brief_s)

    @staticmethod
    def _pending(r: WashRecord) -> bool:
        """Came in over an entry line, still in, and not washed since."""
        return r.entered_at is not None and r.exited_at is None and r.washed_at is None

    # ------------------------------------------------------------ entry line
    def enter(self, track_id: int, ts: float, line: str, frame=None, box=None) -> str:
        """`track_id` crossed `line` inwards. Returns "new" (a new visit: must wash), "washed" (a new
        visit, but their tick is still valid) or "same" (stepped out and straight back in)."""
        with self._lock:
            r = self._recs.get(track_id)
            if r is None:
                r = self._recs[track_id] = WashRecord(track_id=track_id, first_seen=ts, last_seen=ts,
                                                      visit_start=ts)
            r.last_seen = max(r.last_seen, ts)
            if r.entered_at is not None and r.exited_at is not None and ts - r.exited_at <= REENTRY_S:
                r.exited_at = None            # stepped out and straight back in: same visit
                return "same"
            r.entered_at, r.entry_line, r.exited_at, r.alerted_at = ts, line, None, None
            r.went_out_at = None
            if self.valid_s > 0 and self._valid(r.washed_at, ts):
                r.entry_frame, r.entry_box = None, None
                return "washed"
            if r.washed_at is not None:
                r.prev_washed_at = r.washed_at
            r.washed_at, r.washed_s, r.best_s, r.washed_by = None, 0.0, 0.0, None
            r.session_start, r.session_s, r.last_in_sink = None, 0.0, None
            r.entry_frame, r.entry_box = frame, (tuple(box) if box is not None else None)
            return "new"

    def exit(self, track_id: int, ts: float, box=None, in_view=()) -> None:
        """`track_id` crossed the line outwards. Going out always wins: someone seen going out is
        never counted as having come in by appearing (plan §2.1e)."""
        with self._lock:
            r = self._recs.get(track_id)
            if r is None and box is not None:  # renumbered in the doorway: carry on from who it was
                r = self._take_over(track_id, ts, box, set(in_view))
            if r is None:                      # gone out before the first check saw them
                r = self._recs[track_id] = WashRecord(track_id=track_id, first_seen=ts, last_seen=ts,
                                                      visit_start=ts)
            r.went_out_at = ts
            if r.entered_at is not None and r.exited_at is None:
                r.exited_at = ts
                r.entry_frame = None

    def due(self, now: float, in_view=()) -> list[dict]:
        """People whose time to wash after coming in has run out. Each is returned once (marked
        alerted here) with what the alert needs; the caller records it."""
        out = []
        if self.entry_s <= 0:
            return out
        in_view = set(in_view)
        with self._lock:
            for r in list(self._recs.values()):
                if not self._pending(r) or r.alerted_at is not None or now - r.entered_at < self.entry_s:
                    continue
                if r.track_id not in in_view:
                    s = self._successor(r)
                    if s is not None:          # renumbered and washed under the new number
                        r.washed_at, r.washed_s, r.washed_by, r.entry_frame = s.washed_at, s.washed_s, s.track_id, None
                        continue
                r.alerted_at = now
                out.append({"track_id": r.track_id, "person": r.label, "line": r.entry_line, "entered_at": r.entered_at,
                            "best_s": r.best_s, "frame": r.entry_frame, "box": r.entry_box})
                r.entry_frame = None
        return out

    def _successor(self, r: WashRecord) -> WashRecord | None:
        """A number first seen after `r` came in that has washed since, and didn't come in itself."""
        for s in self._recs.values():
            if s is r or s.washed_at is None or s.washed_at < r.entered_at or s.first_seen < r.entered_at:
                continue
            # It didn't come in itself - or it "came in" only by appearing moments after `r`
            # vanished without going out (the tracker lost `r` on the way in).
            appeared_after = (s.entry_line == self.appear_name and r.went_out_at is None
                              and 0 <= s.first_seen - r.last_seen <= PENDING_HANDOVER_S)
            if s.entered_at is None or appeared_after:
                return s
        return None

    def state(self, r: WashRecord, now: float | None = None) -> str:
        now = self.last_ts if now is None else now
        if r.washed_at is not None:
            return WASHED
        if r.last_in_sink is not None and now is not None and (
                now - r.last_in_sink <= self.gap_s or (r.session_s > 0 and now - r.last_in_sink <= self.join_s)):
            return WASHING                    # washing, or paused for a moment (it adds up when they go on)
        if self._pending(r):
            return NO_WASH if r.alerted_at is not None else MUST_WASH
        return TOO_SHORT if r.best_s > 0 else NOT_WASHED

    def get(self, track_id: int) -> WashRecord | None:
        with self._lock:
            return self._recs.get(track_id)

    def prune(self, now: float, in_view=None) -> None:
        """Forget records not seen for `keep_s`. With `in_view`, also settle anyone who left before
        they could be compared with people who left earlier: they keep their own label."""
        with self._lock:
            if self.first_ts is None:
                self.first_ts = now            # checks have started (people seen soon after were already in)
            for tid in [t for t, r in self._recs.items() if now - r.last_seen > self.keep_s]:
                del self._recs[tid]
            if self.cross is not None and self.camera_id is not None:
                for tid, label, why in self.cross.taken_back_for(self.camera_id):
                    self._take_back(tid, label, why)
            if in_view is None:
                return
            for r in list(self._recs.values()):
                if r.label is None and r.track_id not in in_view and not self.brief(r):
                    if not r.reid_done:           # left before being compared: decide with what we saw
                        r = self._recognise(r, now, set(in_view), leaving=True)
                        r.reid_done = True
                    if r.label is None:
                        r.label = self._new_label()
            if self.cross is not None:
                for r in self._recs.values():         # left by a way out: on the way to another camera
                    if (r.at_way_out and r.handed_out_at is None and r.label is not None
                            and r.track_id not in in_view and now - r.last_seen >= HANDOUT_S):
                        r.handed_out_at = now
                        valid = self._valid(r.washed_at, now)
                        self.cross.left(_on_the_way(self.camera_id, r, valid))
                        self._note(r, f"left as {r.label} by the way out: on the way to another camera")

    def _take_back(self, track_id: int, label: str, why: str) -> None:
        """A match from another camera was wrong (`why`): the newcomer gets their own label, and loses
        the tick that came with the match. Lock held."""
        r = next((c for c in self._recs.values() if c.label == label and c.handoff == "matched"), None)
        if r is None:
            return
        if r.pre_arrive is not None:
            r.washed_at, r.washed_s, r.washed_where, r.prev_best_s = r.pre_arrive
        r.pre_arrive = None
        r.label = self._new_label()
        r.handoff, r.handoff_note = "unsure", f"not {label}: {why}"
        r.came_from = r.came_left_at = None
        self._note(r, f"was taken for {label}, but {why}: now {r.label}")

    def set_entry_photo(self, track_id: int, frame, box) -> bool:
        """For a person who must wash and has no entry photo yet (came in by appearing): keep this
        frame for a possible alert. True if it was kept (so the caller can log the entry once)."""
        with self._lock:
            r = self._recs.get(track_id)
            if r is None or not self._pending(r) or r.alerted_at is not None or r.entry_frame is not None:
                return False
            if r.entry_line != self.appear_name or r.entry_box is not None:
                return False               # came in over the line: it has its own photo (or had one)
            r.entry_frame, r.entry_box = frame.copy(), tuple(box)
            return True

    def person_key(self, track_id: int) -> int:
        """A number that stays the same for one person across renumbering and returns (their first
        number): the PPE checks count failed checks per person with it (plan §2.1e)."""
        with self._lock:
            r = self._recs.get(track_id)
            return r.was[0] if r is not None and r.was else track_id

    # -------------------------------------------------------------- PPE notes
    def note_ppe(self, track_id: int, status: dict, ts: float) -> None:
        """The latest (steady) PPE result per item for this person."""
        with self._lock:
            r = self._recs.get(track_id)
            if r is not None and status:
                r.ppe.update(status)
                r.ppe_at = ts

    def note_violation(self, track_id: int, violation_id: int, items, ts: float) -> None:
        with self._lock:
            r = self._recs.get(track_id)
            if r is not None:
                r.violations.append((violation_id, list(items), ts))

    def snapshot(self, now: float | None = None, in_view: set[int] | None = None) -> list[dict]:
        """Every record worth listing (not `brief`), newest first, as plain dicts for the API."""
        with self._lock:
            recs = sorted((r for r in self._recs.values() if not self.brief(r)),
                          key=lambda r: r.visit_start if r.visit_start is not None else r.first_seen, reverse=True)
            now = self.last_ts if now is None else now
            out = []
            for r in recs:
                st = self.state(r, now)
                out.append({
                    "track_id": r.track_id, "state": st, "in_view": bool(in_view and r.track_id in in_view),
                    "seconds": round(r.washed_s if st == WASHED else r.session_s if st == WASHING else r.best_s, 1),
                    "washed_at": r.washed_at, "first_seen": r.first_seen, "last_seen": r.last_seen,
                    "hands_seen": r.hands_seen, "hands_in_sink": r.hands_in_sink, "was": list(r.was),
                    "entered_at": r.entered_at, "entry_line": r.entry_line, "exited_at": r.exited_at,
                    "due_at": (r.entered_at + self.entry_s) if self._pending(r) and self.entry_s > 0 else None,
                    "alerted": r.alerted_at is not None, "washed_by": r.washed_by,
                    "person": r.label, "returned_at": r.returned_at, "reid_done": r.reid_done,
                    "visit_start": r.visit_start, "prev_washed_at": r.prev_washed_at,
                    "prev_best_s": round(r.prev_best_s, 1), "ppe": dict(r.ppe), "ppe_at": r.ppe_at,
                    "violations": [{"id": v, "items": it, "ts": t} for v, it, t in r.violations],
                    "handoff": r.handoff, "handoff_note": r.handoff_note, "came_from": r.came_from,
                    "came_from_name": self.cross.name(r.came_from) if self.cross and r.came_from else None,
                    "came_left_at": r.came_left_at, "washed_where": r.washed_where,
                    "washed_where_name": self.cross.name(r.washed_where) if self.cross and r.washed_where else None,
                    "handed_out_at": r.handed_out_at,
                })
            return out


def _on_the_way(camera_id: str, r: WashRecord, valid: bool):
    from .handoff import OnTheWay
    return OnTheWay(camera_id=camera_id, label=r.label, track_id=r.track_id, left_at=r.last_seen,
                    look=None if r.look is None else r.look.copy(),
                    washed_at=r.washed_at if valid else None, washed_s=r.washed_s if valid else 0.0,
                    must_wash=WashTracker._pending(r), best_s=r.best_s)
