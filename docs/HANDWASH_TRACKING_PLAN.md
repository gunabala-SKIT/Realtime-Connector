# Hand-wash check across two cameras — plan

Status: written 2026-12-10. **H0 (two cameras in one app) is built**: camera 2 is set with
`CAM2_KPPE_CAMERA_SOURCE` ([settings](../kitchen_ppe/README.md#settings-configsenv)). Each page has a
camera picker; showing both feeds side by side on the Live view is left for H3. **H1 (wash-basin
zone, wash timer, per-person tick on camera 1) is built** and ticked a real 13.5 s wash on site.
A tracking test on 2026-12-11 found the tracker renumbers people who are half hidden (doorway,
behind someone), and no tracker setting or bigger model fixed it, so the timer now carries a wash
over to the new number in the same spot and leaves brief numbers off the list. Retest with two
people is next. **H1b (entry line on camera 1, §2.1b) is built**, with people who come back recognised (§2.1c); site test next. H2–H5 not started.
It extends [Kitchen PPE](../kitchen_ppe/README.md).

**Goal:** camera 1 watches the entrance and the wash basin. Camera 2 watches the kitchen. Each person
who washes their hands at camera 1 gets a "hands washed" tick. When they walk on to camera 2, the
system must still know who they are and keep the tick. **Anyone who reaches the kitchen on camera 2
without washing raises an alert**, with a photo from each camera.

**The core problem is identity across cameras.** Each camera's tracker numbers people on its own:
the same cook can be `#5` on camera 1 and `#12` on camera 2. We need one shared ID per person, built
from where and when they left camera 1 and what they look like.

## 1. What we already have

| Existing piece | Where | Use here |
|---|---|---|
| Camera connect/reconnect, RTSP | `kitchen_ppe/backend/cameras/` | **Reuse.** `CameraConfig.load(prefix="CAM2_")` already exists for a second camera; the app wiring (`main.py`) still builds only one. |
| Person detection + BoT-SORT tracking | `kitchen_ppe/backend/detection/` | **Reuse, one tracker per camera.** Tracker state is per model instance, so each camera needs its own. |
| Zones drawn on the picture | `kitchen_ppe/backend/zones/` | **Extend** with new zone kinds: `sink`, `exit`, `entry`, `clean_area`. |
| Pose model, wrists → hand boxes | `kitchen_ppe/backend/ppe/regions.py` | **Reuse** to tell when hands are over the basin. |
| Violations with snapshots, review buttons, dashboard, toasts | `kitchen_ppe/backend/violations/`, `api/` | **Reuse**, with a new item `hand_wash` and two snapshots per alert. |
| Record / auto-label / review tooling | `kitchen_ppe/training/` | **Reuse** `record.py` to record staged walks for testing (§6). |
| GTX 1660 (6 GB) | this machine | Two cameras with YOLO11n at about 10 checks/s each should fit. Measure in H0. |

Hairnet and glove checks carry on unchanged; this adds a third check.

## 2. How it works

```
CAMERA 1 (basin + part of kitchen)               CAMERA 2 (another side of the kitchen)
---------------------------                      ------------------
person appears        -> new shared ID P-07
both hands in `sink`  -> wash timer runs
timer >= 10 s         -> [x] washed 10:03
person leaves by `exit` -> P-07 "on the way"     new person appears in `entry`
                          (time + looks saved)  -> compare with everyone "on the way"
                                                -> best match P-07 -> keeps tick
                                                person enters `clean_area`
                                                -> washed?  yes -> OK
                                                            no  -> ALERT (photo cam 1 + cam 2)
                                                            not sure who -> "unverified"
```

### 2.1 Hand-wash detection (camera 1)

- Draw a `sink` zone over the basin.
- The pose model gives each person's wrists. While **both** wrists are inside the `sink` zone, that
  person's wash timer runs. Gaps of up to about 1 s (a hand leaving to reach the soap) don't reset it.
- When the timer reaches `WASH_MIN_S`, the person is ticked as washed, with the time. A wash that
  stops short is recorded as "too short", with its length.
- `WASH_MIN_S` defaults to **10 s**, the value chosen for this site (§8). Many food-safety guides
  ask for 20 s or more, so it stays a setting.
- Later, if needed: check the tap or soap is actually used. Dwell time alone can be fooled by
  standing with hands near the basin.

**Camera 1's position matters.** It must see the hands at the basin from the side or front. If
people stand with their backs to the camera, the wrists are hidden and the wash can't be measured.

### 2.1b Entry line and wash alert on camera 1 (H1b, asked for 2026-12-11)

A single-camera version of the alert, built before the two-camera matching (H2/H3):

1. **Entry line.** On the Zones page, a new zone kind **Entry line**: two points across the
   doorway. An arrow shows the way in; **Flip** turns it round. (Stored as 2 points; the way in is
   to the right of first → second point, so flipping just swaps them. No new field.)
2. **Crossing.** On every tracker update (about 3 a second, cheap maths, no model) each person's
   feet point (bottom-centre of their box) is checked against the line. Moving from the outside to
   the inside across the line segment is an **entry**. A small margin each side stops someone
   standing on the line from flickering in and out, and coming back in within 10 s of stepping out
   counts as the same visit.
3. **Must wash.** On entry the person is marked **Must wash hands**, with a countdown, on the
   dashboard (badge on the person, Hand washing card, and a toast). A photo is taken at the line.
4. **Washed.** A wash of `KPPE_WASH_MIN_S` at the basin after the entry turns it into **Hands
   washed HH:MM**: the same timer and tick as now. Each entry needs a new wash; a tick from
   before the entry doesn't count.
5. **Alert.** Not washed within `KPPE_ENTRY_WASH_S` (default 60 s) of the entry: a `hand_wash`
   alert in Violations with the entry photo ("no hand wash", or "wash too short: n s"), reviewed
   with the same buttons as PPE alerts, and counted in a **No hand wash** card. One alert per entry.
6. **Not alerted:** walking back out over the line before the deadline. A person the tracker
   renumbers keeps their entry through the carry-over; and if they're out of view at the deadline
   but a number first seen after the entry washed since then, that wash counts for them.
7. **Off unless** the camera has an entry line, a wash basin zone and the pose model. Nothing
   else changes: PPE zones, checks and alerts work as before.

### 2.1c Recognising people who come back (camera 1, asked for 2026-12-11)

The tracker gives a new number to anyone who leaves the picture and returns. Asked for: a person
who washed, went out and came back in must be recognised and shown as already washed.

- **Signature:** an HSV hue/saturation histogram of the shirt, inside the shoulder-hip quad from
  the pose model (no new model), taken only when both shoulders are found and the person's box
  doesn't overlap anyone else's. Measured on the 2026-12-11 clip: whole-box colours didn't separate
  people (walls and shelves dominate); shirt-only did (same person 0.37–0.48 from 3 looks,
  different people 0.77–0.91).
- **Rule:** after 3 clean looks a new number is compared with people who left within the hour;
  a match within 0.6 that beats the next candidate by 0.15 is that person back (label, tick and
  history carried over); otherwise a new person. Labels (P1, P2, ...) are only given after this, so
  nobody gets two.
- **Wash validity** (the open question in §8): a tick lasts `KPPE_WASH_VALID_S` (default 60 min)
  across entries; 0 = wash on every entry.
- **Replay of the clip through the real code:** both returns recognised. One extra label where the
  two people swapped places close together while both in view (a tracker swap, not a return).
- **Limits:** clothes only, so identical uniforms defeat it (a deep re-identification model is H4).

### 2.1d Fixes from the screen recording (camera 1, 2026-12-12)

An 88 s recording of the dashboard (10:17:55–10:19:25) with one person washing twice and walking
out and in, checked against the app log and the alerts it saved:

1. **No entry was caught**, only exits. The door panel hides the doorway, so the tracker first sees
   people already past the line. Fixed with `KPPE_ENTRY_MODE=appear` (default): once an entry line
   is drawn, anyone new who isn't recognised as coming back (§2.1c) came in when first seen; not in
   the first 15 s after the start (people already inside). The line still catches exits;
   `line` keeps the crossing-only rule for cameras that see the doorway.
2. **PPE results vanished when the person left.** The People today card (replacing Hand washing)
   keeps one row per person: hairnet and gloves as last seen, hand wash, times, violations.
3. **A 14 s wash showed as "too short: 9 s"**: the hands left the basin zone for a few seconds.
   Breaks up to `KPPE_WASH_JOIN_S` (8 s) now pause the wash and it adds up; `KPPE_WASH_GAP_S` 2.5 → 4.
   Redrawing the basin zone to include the tap and the front of the bowl also helps.
4. **The hairnet badge flipped** with each check while the person was bent over the basin. Badges
   now show what 2 of the last 3 checks agree on (else what they showed before). The violation
   rule (3 failed checks in a row) is unchanged.
5. **"Hairnet needed"** before the first check read as a failure: now "checking...".
6. **Old people stayed listed** for an hour, some without a label: the card shows the last 15
   minutes (older folded away) and everyone gets a label when they leave.
7. **A returning person lost their earlier attempt**: kept as "last try n s".

Not fixed in code: masks (needs a model trained with mask examples) and people hidden by the door or
passing very close to the lens (camera placement).

### 2.1e Fixes from the test recording (camera 1, 2026-12-14)

A 2-minute recording (10:35-10:37) of one person coming in, washing, and going out and in four
times, checked against the app log and the alerts saved:

- **Worked:** came in (P3, "must wash"), washed (ticked 10:35), recognised coming back twice.
- **False alert #182 (going out counted as coming in):** in the doorway the tracker renumbered him
  (#19 -> #21); the line saw #21 go out, then the appearance rule, deciding a moment later, counted #21
  as having come in. Fix: going out always wins (`went_out_at`), also when the line sees it before
  the first check.
- **False alert #181:** #19's duty to wash didn't pass to #21, because hand-over was off at the
  picture's edge. Fix: at the edge, a hand-over within 0.1 of the frame and the usual 3 s passes on
  a duty to wash only - never a wash tick, so a wrong guess can't let anyone skip washing.
- **Third return not recognised (P4):** most likely the earlier walk-throughs (P1, P2) matched about
  as well as P3 and the "two alike: don't guess" rule made a new person; possibly the window light
  at the doorway changed the colours. Fix: close matches that look alike (0.5 or less) and were never
  in the picture together are one person's visits and are joined. Every re-ID decision is now logged
  with its distances, so the next test shows which it was.
- **No hairnet alert:** the count of failed checks was kept per tracker number, which changed on every
  visit, and bent over the basin most checks were "can't tell". Fix: counted per person (their first
  number, kept by the wash timer across renumbering and returns) and remembered for the cooldown.
- **Camera clock** shows 01-01-1970: set its time in the camera (the app's own times are right).

### 2.1f Same-place re-ID (camera 1, 2026-12-14 afternoon)

A 99 s recording (14:59:40-15:01:20), one person coming in, washing, and walking out and in: every
return became a new person (P2, P3, P4) and a false hand-wash alert (#208) followed. The new re-ID
log line gave the reasons:

- **Walk-throughs (#5, #8, #9):** no decision at all - fewer than 3 clean looks before leaving, so
  each was given its own label when it left.
- **#12:** compared, and 0.90 from the person's own first visit.

A replay of the recording's camera picture through the same pose and shirt code: within one visit at
the basin, looks a second apart differed 0.18-1.0 (partly the dashboard overlays in the recording).
The shirt's measured colour depends on where it is: at the basin (warm light) hue above 160 (red),
saturation ~75, brightness ~70; at the door (daylight) neither red range, saturation ~50, brightness
110-140. Door-to-door looks of the same person on different visits agreed (0.13-0.50); door-to-basin
didn't (0.75-0.93).

Fixes: each look is kept with its place (box centre); a new person's looks are compared with the
earlier person's looks within 0.15 across and 0.2 down, the middle of those closest distances
taken, and a match needs 0.5 or less there (any-place comparisons keep 0.6); the hue histogram wraps
round red; and a person who leaves before being compared is compared then with the looks they got
(1 is enough), so a walk-through can be recognised too.

Limit: the test had one person, so how close two different people in similar shirts come at the
same place is still unmeasured; and lighting at a place still changes over the day. A learned
re-identification model (H4) would be steadier against light, but needs a model download.

### 2.1g Waiting on a tie (camera 1, 2026-12-14 15:25)

A 110 s recording (15:25:03-15:26:53): 3 of 4 returns recognised (P2 0.07, 0.55, 0.16). The miss:
`#21: two different people match about equally (P2 0.38, P1 0.44)` - P1 an earlier 6 s visit at
15:22:52 - made a new person P3 after 3 looks; the tracker then renumbered the person (#21 -> #22,
recognised as P2) and P3's "must wash" ran out into false alert #212.

Fix: on a tie the decision waits for more looks, up to `REID_GIVE_UP_S` (20 s) after they appeared
or until they leave, and is then a new person as before. A look taken where a candidate was never
seen now scores against that candidate (its closest look anywhere, usually far as the light
differs) instead of being skipped, so the candidate seen and matching in more of the same places
wins - in this case P2, the only one seen at the basin. While undecided no "must wash" is shown; if
it becomes a new person, the deadline counts from when they appeared.

### 2.1h Lost on the way in (camera 1, 2026-12-14 15:56)

A 112 s recording (15:56:51-15:58:43): all four returns recognised as P2 (0.16, 0.25, 0.30, 0.26).
One false alert, #214: the person came in at the door as #4 (P1, must wash), was lost for about a
second walking past the door panel, and came back as #6 half the picture away - too far for the
hand-over (0.2) - and became P2, who washed. P1's duty stayed and ran out; P1 was joined into P2
only later, after the alert.

Fix: someone who came in, must still wash and hasn't gone out, last seen up to 4 s ago, passes the
duty to the next new number anywhere in the picture (people don't vanish inside the kitchen). Only
a duty to wash passes this way, never a tick. And the deadline check's backstop now also accepts a
wash by a number that "came in" only by appearing within 4 s of the person being lost.

### 2.1i Camera 2 lagging (the phone, 2026-12-15)

The phone (IP Camera Lite, 1920x1080 at 30 fps) as camera 2 lagged further and further behind and
timed out about once a minute (reconnects at 10:33, 10:35, 10:36, 10:37). Cause: person detection,
the PPE checks and the live-view encoding all ran on the thread that reads the camera, so reading
stopped for ~110 ms three times a second, the stream's buffer filled, and the picture fell behind
until the read timed out. Camera 1 (640x360 at 20 fps) kept up, so it never showed.

Fix: the reading thread only reads and keeps the newest frame; a live-view thread encodes the newest
frame at up to 15 fps; a hooks thread runs detection and the checks on the newest frame, in order,
skipping frames that came while the last check ran (detection only looks every 0.3 s anyway).

### 2.1j New people taken for earlier ones (camera 1, 2026-12-15 15:46-16:00)

Camera 2 off; camera 1 only. From the alert photos and the log: P3 was a woman in a dark kurta
(15:46). At 15:56 a man in a white shirt (#50) was "recognised as P3 coming back (P3 0.59, P2 0.60)";
he came back as #64 (P3 0.19 - him again, but under her label), and at 15:59 a woman in yellow
(#71) followed into the mixed-up P3 record (0.41). On single photos the white shirt and the dark
kurta are 0.88-0.96 apart, so the shirts weren't the trouble: P2 at 0.60 was just over the 0.6 limit
and so wasn't counted as a rival - a tie taken as a clear match. Once joined, P3's looks were a mix
of two people, which drew in a third. Also seen: P4 (#31) - the tracker kept one number across two
women crossing at the door (0.46 apart in colour); re-ID can't undo that.

Fixes: anyone within `REID_MARGIN` (0.15) of the best is a rival, whatever their distance, so 0.59
against 0.60 waits for more looks and then, still tied, is a new person. And a person is passed on
"by the way out" only after 2 s gone (`HANDOUT_S`): camera 1's way out runs along the bottom edge
next to the basin, where the tracker drops and renumbers people for a moment - each time they were
put "on the way", where a stranger on camera 2 could have been matched to them.

Tried and dropped: scoring the second-closest look instead of the closest (steadier against a stray
look) raised true returns on the 14 Dec recordings from 0.25-0.33 to 0.37-0.47 and turned one
correct return into a tie. The 14 Dec replays are unchanged by the kept fixes.

### 2.2 Matching the same person on camera 2

Three clues, used together:

1. **Time and route (main clue).** People leave camera 1 by the `exit` zone and reach camera 2's
   `entry` zone after a walk of, say, 3–15 s. This window is measured on site. A newcomer on camera 2
   is only compared with people who left camera 1 inside that window. When people walk through one
   at a time, this alone usually leaves exactly one candidate.
2. **Appearance.** Each person's picture becomes a short "fingerprint" vector, so similar-looking
   people give similar vectors. Several fingerprints are kept per person while they are on camera 1.
   - First version: colour histograms of the upper and lower body. No model, no licence question.
   - If that isn't enough: a person re-identification (ReID) model such as OSNet. See §4 for
     licences.
3. **Shared floor, only if the two views overlap.** Click 4 matching floor points in each camera
   once. The two pictures then map onto one floor plan, and a person standing on the same floor spot
   at the same moment in both cameras is the same person. This is the most reliable clue, so it's
   worth placing the cameras for it if possible.

**Deciding a match.** Each candidate gets a score from time and appearance. When several people
arrive together, they are assigned together, so each person can be used once (Hungarian method).
The match is accepted only if the best score is high enough **and** clearly ahead of the second
best. Otherwise the person is **unknown**.

**Within one camera** the tracker can also lose and re-number a person, for example when someone
walks in front of them at the basin. That would lose their tick. Turning on BoT-SORT's own
appearance option (`with_reid`) and re-linking a "new" track to a person who just vanished nearby
keeps the shared ID.

### 2.2a What was built (H2, 2026-12-15)

- **Zones:** `way_out` (camera 1: the floor where people leave towards camera 2) and `way_in`
  (camera 2: where they come into view), areas by the feet, requiring nothing. Drawn on the Zones
  page ("Way out to another camera" / "Way in from another camera"). Instead of the `exit` / `entry`
  names above, as `entry` is already camera 1's entry line.
- **On the way** (`ppe/handoff.py`, one `Handoff` shared by every camera's monitor): someone last
  seen in a way out who leaves the picture, with their label, tick (if still valid) and shirt
  signature. Seen again on the same camera: taken off.
- **Matching:** someone first seen in a way in (within 3 s of appearing) is compared, after 2 clean
  looks, with the people on the way from other cameras who left at most `KPPE_HANDOFF_WINDOW_S`
  (30 s) earlier. Arrivals close together are assigned together (each person once, smallest total
  distance). One candidate: accepted unless the clothes clearly differ (> 0.9). Several: the best must
  be within 0.7 and 0.15 ahead of the next. Not clear: wait for more looks up to 8 s, then a new label
  marked "not sure who". Nobody on the way: the usual one-camera rules (coming back, or new).
- **Matched:** the person carries on with their label and tick; coming back to a camera they were
  on before joins their earlier record there. Labels (P1, P2, ...) are shared by all cameras.
- **Shown:** People today on every camera with a basin or a way zone ("Came from Kitchen camera 1",
  "Hands washed 10:03 on Kitchen camera 1", "Not sure who"); `GET /api/handoff`; each decision in
  the log as a "Re-ID" line.
- **Not yet:** the alert on camera 2 (H3), the scoring tool for recorded walks, and measuring the
  real walk time on site.
- **Fixed after the first walk (2026-12-15 12:28, recording "SKS002 ... 12-28-03"):** P2 washed at
  12:25 on camera 1, walked to camera 2 and became P3 "not washed". Two causes: (1) both way zones were
  drawn as lines (camera 1: a 1 % strip along the bottom edge, camera 2: a thin diagonal), so the feet
  point (at the frame edge, y = 1.0) was never inside; (2) camera 2 saw him at 12:28:40, camera 1 held
  him until 12:28:45, so when camera 2 asked, nobody was on the way yet ("none" - local rules, a new
  label). Now: `zones.geometry.at_way` - feet inside or within 5 % of the zone, or for a zone drawn as a
  line (area/perimeter < 0.02) the box crossing it; and `match` waits (up to `WAIT_S`, 8 s) when nobody
  is on the way yet, with `EARLY_S` 2 -> 8 s.

### 2.2b Three or four people at once (2026-12-21 10:45-11:09)

The first test with 3-4 people walking between the cameras. From the log and the alert photos:
- Only 4 people were matched from camera 1 to camera 2; camera 2 gave about 8 others new labels.
- **Camera 1's way out is the whole bottom edge,** where people stand at the basin and walk under
  the camera. The tracker lost them there for a few seconds at a time, so they were put "on the
  way" again and again (P12 12 times, P21 8 times in 2 minutes), and camera 2 matched a newcomer to
  P12 "by time only" while P12 was still in camera 1's kitchen.
- **Records went to the wrong person in the crowd:** with three people at the basin, a lost
  woman's record (P7) went to the man beside her (near hand-over), and then a woman in blue was
  "recognised" as that mix (P7 at 0.43).
- "The only one on the way" was accepted at 0.87 and 0.78 apart (the same person: 0.50-0.55).
- The log lines didn't say which camera they came from.

Fixes:
- **One person can't be on two cameras:** when someone matched on camera 2 turns up again on the
  camera they "left", the match is taken back - camera 2's person gets their own label ("not sure
  who") and loses the borrowed tick (`Handoff.back` / `taken_back_for`, `WashTracker._take_back`).
- **Crowd hand-overs:** a new number doesn't take over a lost record when two lost people are
  about equally near (within 0.05), and the any-distance kind (§2.1h) not when there's another
  newcomer in view or more than one person who must wash was lost.
- **Checked after a hand-over:** after 3 looks the new number is compared with the record it took
  over; further than 0.7 apart, it's split off - the lost person's record goes back as it was, and
  the new number starts as itself (and is compared with people who left as usual).
- **The only one on the way:** accepted up to 0.7 apart (was 0.9).
- **Log lines** carry the camera's name ("Re-ID [Kitchen camera 2] ...").

Still to do on site (zones, not code): draw camera 1's way out as an area on the floor at the door
people leave by towards camera 2, not along the whole bottom edge; draw camera 2's way in as an area
on the floor in its doorway (the phone was moved, so the old diagonal line no longer matches the
door); and for people walking back, a way out on camera 2 over the same doorway and a way in on
camera 1 over the same door.

### 2.3 The alert rule (camera 2)

When a person enters camera 2's `clean_area`:

| Who we think it is | Washed? | Result |
|---|---|---|
| Matched to a camera-1 person | Yes, within the wash validity | OK, shown green with the tick |
| Matched | No, or "too short" | **Alert** `hand_wash`, with the camera-1 photo (at the exit) and the camera-2 photo |
| Unknown: no confident match, or came in by another way | — | **Unverified**: a review item, not an alert (can be changed by a setting) |

How long a wash counts (**wash validity**) is a policy setting: for example until the person goes
back out past camera 1, or a fixed number of minutes.

As with PPE, the alert is confirmed over a few checks and then waits a cooldown, so one person gives
one alert, not many.

### 2.4 What the dashboard shows

- **Live:** both cameras side by side. Each person shows their shared ID and a tick, a cross or a
  question mark for hand-washing.
- **People today:** one row per shared ID: first seen, wash time and length, cameras visited, and
  status.
- **Violations:** `hand_wash` alerts with both photos, reviewed with the same Acknowledge, Close and
  False alarm buttons.
- **Unverified:** people camera 2 couldn't match, for a supervisor to check.

## 3. Why this is hard in a kitchen

- **Everyone looks alike.** Same uniform, apron and hairnet, so appearance fingerprints are close.
  Time and route must do most of the work. Coloured aprons per role would help.
- **Groups.** Three people in identical uniforms walking in together can be swapped. A swap between
  a washer and a non-washer is the worst case: a missed alert or a false one.
- **Hidden hands at the basin**, if camera 1 sees people from behind.
- **Other ways into the kitchen.** A back door that skips camera 1 produces "unknown" people.
- **People going back and forth** between the two areas. The wash validity rule decides what
  happens.

None of these can be judged without the real camera positions, so the first measurement is on site
(§6).

## 4. Models and licences

| Option | Licence | Notes |
|---|---|---|
| Colour histograms (OpenCV) | Apache-2.0 (OpenCV) | First version. Weak against identical uniforms, but with a tight time window it may be enough. |
| OSNet via [Torchreid](https://github.com/KaiyangZhou/deep-person-reid) | Code believed MIT, **not yet confirmed** | Small, fast ReID model. **The public weights are trained on datasets like Market-1501, which is marked research-only, not commercial** ([dataset card](https://huggingface.co/datasets/Lekim89/market1501), a mirror; confirm at the [source](https://www.microsoft.com/en-us/research/?p=351797)). |
| [BoxMOT](https://pypi.org/project/boxmot/) | AGPL-3.0 | Trackers plus ReID weights (OSNet, CLIP-ReID). Same AGPL question as Ultralytics, and the same dataset question for the weights. |
| ReID trained on our own staged walks | Ours | Train on consenting staff walking between the cameras (§6). Avoids the dataset licence problem; needs labelled walks. |

**Recommendation:** start with time window plus colour histograms. Add a ReID model only if the
staged walks show it is needed, and settle the weights' licence before shipping it.
**No face recognition:** it raises privacy and consent problems, and hairnets and masks cover the
face anyway.

## 5. Privacy

- Shared IDs are anonymous (`P-07`), never names.
- Appearance fingerprints are kept only while needed and deleted at the end of the shift; alert
  snapshots follow the existing retention.
- Staged test recordings: consenting people only, kept local and gitignored, as for PPE.
- Body-appearance matching can count as personal data under data-protection law. Check the local
  rules and put up signs.

## 6. How we test it

**Staged walks** with 2–4 consenting people, recorded on both cameras with known order and known
washing. Scenarios:
1. One person at a time, all wash.
2. One person skips the wash. It must alert.
3. One person washes for only 8 s. It must alert as "too short".
4. Two people walk through together, one washed and one not. This is the hardest case.
5. Same uniforms on everyone.
6. Someone enters camera 2 without passing camera 1. It must be "unverified", not matched to
   someone else.
7. Someone goes back out and comes in again.

**Measured, per person:**
- Wash detection: ticked when they washed, not ticked when they didn't.
- Handoff: matched to the right person, matched to the wrong person, or left unknown. **Wrong
  matches matter most**, because they cause missed alerts and false alarms.
- End to end: alerts raised correctly, missed and raised falsely.

**Proposed targets**, to agree before the pilot:

| Measure | Target |
|---|---|
| Wash detection (camera sees the hands) | ≥ 95% correct |
| Handoff, people walking one at a time | ≥ 98% right, ≤ 1% wrong (the rest "unknown") |
| Handoff, people walking in pairs | measure first; don't promise |
| False hand-wash alerts | ≤ 1 per shift |

## 7. Build phases

| # | Scope | Rough size |
|---|---|---|
| **H0** | Two cameras in one app: a runner and a tracker per camera, zones per camera, camera picker in the zone editor, both feeds on the Live view; measure GPU load | 3–4 days |
| **H1** | `sink` zone, wash timer, per-person tick on camera 1, staged wash test (scenarios 1–3 on camera 1 only) | 3–4 days |
| **H1b** | Entry line on camera 1: crossing check, "must wash" countdown, `hand_wash` alert with the entry photo (§2.1b) | 1–2 days |
| **H2** | Shared IDs: `exit` / `entry` zones, people "on the way", time window, colour-histogram matching, joint assignment, unknown handling, re-linking within a camera; scoring tool for recorded staged walks | 1–1.5 weeks |
| **H3** | Alert rule on `clean_area`, two-photo snapshots, People today and Unverified views, tests with synthetic tracks; full staged test (scenarios 1–7) | ~1 week |
| **H4** | Only if H3 misses the targets: ReID model (licence settled first) or a floor-plan mapping for overlapping views | 1 week |
| **H5** | Pilot on site for a week: tune the time window, thresholds and wash validity | 1 week |

## 8. Decisions

### Answered (2026-12-10)

| Question | Answer | What it changes |
|---|---|---|
| Camera positions, overlap | Camera 1 is the current kitchen camera. Camera 2, for testing, is a phone streaming RTSP. **The views don't overlap.** | No shared-floor clue (§2.2 clue 3). Matching relies on time and appearance. |
| Hands visible at the basin | **Yes**, camera 1 sees the basin from the side/front. | Wash detection (§2.1) can use the pose wrists as planned. |
| Route | Camera 1 shows the basin **and part of the kitchen**. Camera 2 shows another side of the kitchen that camera 1 doesn't cover. | The `clean_area` rule applies on **both** cameras: someone who walks from the basin area into camera 1's kitchen part without washing is caught on camera 1 itself. The handoff is camera 1's kitchen side → camera 2. The walk time between them is measured in H2. |
| People walking together | About **1 or 2**. | Pairs are the hard case (§6 scenario 4); with at most 2, joint assignment has only 2 candidates to swap. |
| Minimum wash time | **10 s** | `WASH_MIN_S` default becomes 10 s. Many food-safety guides ask for 20 s or more, so this stays a setting. |

### Still open

1. **Wash validity:** how long a wash counts, for example until the person goes back past the basin
   area, or a fixed number of minutes.
2. **Unknown people:** review item only (recommended), or alert as well?
3. **Licensing:** the same Ultralytics AGPL decision as Kitchen PPE, plus ReID weights if H4 is
   needed.
