# Kitchen PPE

Watches kitchen cameras and flags anyone **not wearing a hairnet** in the kitchen, or **not
wearing gloves** at a food-prep table, with an evidence snapshot for every alert. This is a
standalone product: its own package, its own port (**8300**), and it imports nothing from
`garment_cv`, `manufacturing_intel` or the Reality Connector phases. The reusable parts were copied
in, following the repo's rule.

Full analysis, model research and roadmap: [`docs/KITCHEN_PPE_PLAN.md`](../docs/KITCHEN_PPE_PLAN.md).

## Status

| Plan phase | Scope | State |
|---|---|---|
| **P0** | Camera, person detection + tracking, PPE zones, violations database + review API, dashboard | **Done** |
| **P2** | Pose-based head/hand positions, compliance rules, confirmation, violations with snapshots | **Done** |
| **P1** | Kitchen PPE detector trained on public data (Kitchen Hygiene Gear, CC BY 4.0) | **Done**: dataset cleaned, full model trained and scored ([below](#training-p1)) |
| **P3** | Site footage, fine-tuning, crop classifiers | **Started**: record → auto-label → review → fine-tune tooling built and used on one test kitchen ([below](#site-fine-tuning-p3)); more kitchens, held-out days and crop classifiers not done |
| P4 | Pilot | Not started |

**The app runs `ppe_site_hn.pt`, fine-tuned on one test kitchen.** It started from the public-data
model `ppe.pt` ([Training](#training-p1)) and learned from staged clips recorded with the kitchen's
own camera. On held-back kitchen photos it catches 98% of missing hairnets and 78.5% of bare hands
with no false alarms, against 0% and 3% for `ppe.pt`. Those photos come from the same afternoon
and the same person, so the scores are optimistic. Clips from other days, light and staff come
next ([Site fine-tuning](#site-fine-tuning-p3)). Model files are gitignored: on a new machine,
copy them over or retrain. Without one the checks stay off, and the Live view and status page say
why.

## Run it

```
copy kitchen_ppe\configs\.env.example kitchen_ppe\configs\.env    # then set KPPE_CAMERA_SOURCE
python -m kitchen_ppe                                              # http://127.0.0.1:8300
```

`KPPE_CAMERA_SOURCE` can be a webcam index (`0`), an `rtsp://` URL, or a video file (it loops). Uses
the repo's existing venv and pinned packages and needs nothing new. Models:

| File | What for | Where it comes from |
|---|---|---|
| `yolo11n.pt` (repo root) | finding and tracking people | already in the repo |
| `kitchen_ppe/models/ppe.pt` | hairnet / no_hairnet / glove / no_glove (+ mask classes, unused) | trained here (plan P1), 5.5 MB, gitignored; see [Training](#training-p1) |
| `yolo11n-pose.pt` (repo root) | head and hand positions | stock Ultralytics weights, 6.3 MB, gitignored like `yolo11n.pt`. On a new machine: `https://github.com/ultralytics/assets/releases/download/v8.3.0/yolo11n-pose.pt`. Without it the checks still run, with lower accuracy (below) |

Model files are never fetched automatically: a missing file is reported, not downloaded.

1. **Zones** page: click the corners of an area, name it, and tick what's required there.
   - **Hairnet**: draw it on the **floor** (usually the whole kitchen). A person is inside when
     their feet are.
   - **Gloves**: draw it on the **prep-table top**. A person is inside when a **wrist** (from the
     pose model) is over it. Without pose, the 35–75% height band of their box stands in.
   - Zones may overlap. A person's requirement is the union of every zone they're in.
2. **Dashboard → Live**: people, track ids and zones on the camera. Box colour: red = failing a
   check, green = all required PPE seen, amber = can't tell yet, grey = nothing required. The side
   list shows each item: *on*, *no hairnet 2/3* (counting towards confirmation), or *can't tell*.
   A toast appears when a violation is logged.
3. **Dashboard → Violations**: today's counts, a status filter, the evidence snapshot, and review
   buttons: **Acknowledge**, **Close**, **False alarm**. False alarms keep their own status because
   they're the hard negatives for retraining (plan §5, step 3).

## How a decision is made

The rules are ported from `phase14_ppe/compliance.py`. Each check (about once a second, on the
monitor's own thread, so the video never waits) looks at every tracked person who is in a zone:

1. **Pose:** the person's box is matched to a pose detection by overlap. The head box is centred
   just above the face keypoints and sized from the shoulder width. Each visible wrist gives a
   hand, placed a little past the wrist along the forearm. **Back to the camera** (no face
   keypoints, both shoulders visible): the head is estimated above the shoulders, and only an
   explicit hairnet or bare-head detection counts there, never "no hairnet seen".
2. **Zones again, with real hands:** gloves are required only if a wrist is over a gloves zone.
   Standing next to the table with your arms down doesn't count.
3. **Per item:**
   - **Hairnet:** a hairnet detection centred on the head counts as *worn*; a bare-head detection
     counts as *missing*; if both, the more confident one wins. A head the pose model located,
     fully in frame and not hidden behind someone, with no hairnet seen, is *not seen*. That counts
     as failing only when `KPPE_HAIRNET_ABSENCE_COUNTS` is on. It is off by default, because with
     the current model it wrongly fails about 6% of people who are wearing one.
   - **Gloves:** judged per visible hand. **One bare hand is a violation.** A hand with no
     detection, or hidden hands, is *can't tell*, never *missing*. Hands disappear behind food and
     pans too often.
   - **Can't tell is never a violation:** people under 80 px, heads cut off by the frame top,
     people >40% covered by someone else, and items the loaded model has no class for.
4. **Confirmation:** a violation is logged after `KPPE_CONFIRM_CHECKS` (3) failing checks in a row
   for the same tracked person. "Can't tell" neither advances nor resets the count. The same
   person/item isn't logged again for `KPPE_COOLDOWN_S` (300 s), unless they wore it for 3 checks
   in between: putting the hairnet back on and taking it off again is a new incident.
5. **Evidence:** the snapshot has the person boxed in red, their head/hand regions in amber, the
   deciding detections (green = item, red = bare), and a caption with person, missing items, zone
   and time.

**Without the pose model**, fixed regions of the body box stand in for the head and hands. Then
only an explicit bare-head or bare-hand detection can fail anyone, because "no hairnet seen"
means nothing when we don't know where the head is. The Live view shows a warning while this is
the case.

The class names of every dataset in the plan work as they are: `hairnet`, `no_hairnet`, `glove(s)`,
`no_glove(s)`, `bare_hand`, and the cheese-plant set's `cofia`/`guante`. A model with only some of
them (e.g. gloves only) checks only those items; the others show *can't tell*.

## Settings (`configs/.env`)

| Key | Default | Meaning |
|---|---|---|
| `KPPE_PPE_ENABLED` | `true` | |
| `KPPE_PPE_MODEL` | `kitchen_ppe/models/ppe.pt` | the kitchen PPE detector (relative paths are from the repo root); set it to a site fine-tune such as `kitchen_ppe/models/ppe_site_hn.pt` once there is one |
| `KPPE_POSE_MODEL` | `yolo11n-pose.pt` | COCO keypoint model |
| `KPPE_PPE_CONF`, `KPPE_POSE_CONF`, `KPPE_KEYPOINT_CONF` | `0.25`, `0.4`, `0.5` | confidence thresholds |
| `KPPE_CHECK_INTERVAL_S` | `1.0` | seconds between checks |
| `KPPE_CONFIRM_CHECKS` | `3` | consecutive failing checks before a violation |
| `KPPE_COOLDOWN_S` | `300` | don't re-log the same person/item within this |
| `KPPE_MIN_PERSON_PX` | `80` | smaller people are not judged |
| `KPPE_HAIRNET_ABSENCE_COUNTS` | `false` | a clearly visible head with no hairnet seen counts as missing |
| `KPPE_PPE_DEVICE`, `KPPE_PPE_IMGSZ` | auto, `640` | |

Camera, person-detection and storage settings are listed in `configs/.env.example`.

## Training (P1)

```
python -m kitchen_ppe.training.prepare_dataset      # zip -> clean YOLO dataset, ~7 min
python -m kitchen_ppe.training.train                # all 16.7k images, 60 epochs, ~29 h on the GTX 1660
python -m kitchen_ppe.training.train --resume       # continue an interrupted run from its last epoch
python -m kitchen_ppe.training.unique --model kitchen_ppe/models/ppe.pt   # boxes, one copy per picture
python -m kitchen_ppe.training.evaluate              # per person, app defaults, one copy per picture
```

`--pilot` trains a quick 36%-of-train, 10-epoch model (~2 h) as `ppe_pilot.pt`.

The dataset is [Kitchen Hygiene Gear v5](https://zenodo.org/records/16329852) (Alashrafi &
Badawood 2025, CC BY 4.0, 1.9 GB). It goes to `training/datasets/raw/kitchen_hygiene_gear.zip`;
`prepare_dataset` checks its MD5 first. Datasets, runs and models are gitignored.

### The published splits leak, so prep re-splits them

Measured on the download and checked by eye on contact sheets:
- **Same photo in train and test.** The set merges Roboflow exports with 2–6 augmented copies of
  each photo: rotated 90°/180°, flipped, sheared, noise, cutout squares. The copies landed in
  different splits.
- **Same camera in train and test.** 34 videos (`glove01_mp4-25`, `Frame_12_802_108`, …) were
  split frame by frame. Fixed CCTV cameras also link *across* videos, because the static room
  dominates the image.

Prep links images that are byte-identical, or whose 64-bit difference hashes are within 3 bits in
any of 8 rotations/flips, or that share a Roboflow source name and are within 12 bits (the valley
of the measured same-name distance histogram), or that are frames of one video. Every linked
group then goes into **one** split:
- **Photo groups** (≤ 12 images, no video frames): one copy is kept, preferring test, then valid,
  then train.
- **Camera scenes** (video frames, or larger groups): all frames are kept. The whole scene goes to
  one split, balanced largest-first towards 80/10/10.

| Split | Published | Copies removed | Scenes | Cleaned |
|---|---|---|---|---|
| train | 25,213 | 8,441 | 203 | **16,724** |
| valid | 3,130 | 604 | 18 | **2,547** |
| test | 3,028 | 236 | 29 | **2,819** |

File names become short numbers, because the Roboflow names exceed Windows' 260-character path
limit. `manifest.csv` maps each file back to its original name and published split. All 7 classes
are kept; the checks use the 4 hairnet/glove ones. The paper's 0.857 mAP50 was measured on the
leaky split, so it is not comparable with the numbers below.

### Copies inside a split

Keeping a scene whole also keeps the dataset's augmented copies of its frames (rotated, flipped,
noisy) together in one split. That is no leak, but a score counts those pictures 2–6 times,
rotated people included: 769 of the 2,819 test images (27%) are copies of another test image.
`unique.py` lists one copy per picture. An image is left out when it is byte-identical to one
already kept, shares its source name within 12 bits, or (not for video frames, and not for
low-detail hashes such as plain white backgrounds) is within 3 bits of it. Only direct copies
count, never chains: in a first try, chained matches merged different moments of one CCTV camera
and different photos on white backgrounds. Checked by eye on samples of the pairs left out.

### Full model, `ppe.pt` (2026-12-09)

YOLO11n from COCO weights; all 16,724 train images; 60 epochs; batch 16; `amp=False`; about 29 min
per epoch, **~29 h** on the GTX 1660. The run was cut off once in epoch 59 (the session running it
ended) and finished with `--resume`. Validation mAP50 levelled off from about epoch 30 (0.61 →
0.64). The last 10 epochs, without mosaic, added the final +0.01. The best epoch was 57
(validation mAP50 0.641, mAP50-95 0.334); that is the one saved.

Scored on the test split with **one copy per picture** (2,050 of its 2,819 images; see
[Copies inside a split](#copies-inside-a-split)), boxes:

| Class | Precision | Recall | mAP50 | Pilot mAP50 |
|---|---|---|---|---|
| hairnet | 0.79 | 0.87 | **0.88** | 0.76 |
| no_hairnet | 0.63 | 0.50 | **0.56** | 0.27 |
| glove | 0.85 | 0.74 | **0.81** | 0.59 |
| no_glove | 0.68 | 0.47 | **0.55** | 0.32 |
| all 7 | 0.73 | 0.66 | **0.70** | 0.51 |

Counting every copy, as `train.py` prints it, gives slightly lower scores: all 7 0.68 (pilot
0.49), `no_hairnet` 0.51, `no_glove` 0.53.

**Per person** (`evaluate.py`; how it works is under the pilot below). Same pictures: 470 people
with a labelled head (103 without a hairnet) and 672 with labelled hands (235 with a bare hand):

| Threshold | Hairnet absence counts | Hairnet: catch / false alarm / precision | Gloves: catch / false alarm / precision |
|---|---|---|---|
| 0.35 | yes (old default) | 82% / **6.8%** / 77% | 60% / 1.8% / 95% |
| 0.35 | no | 62% / 0.3% / 98.5% | 60% / 1.8% / 95% |
| 0.25 | yes | 83% / **6.5%** / 78% | 67% / 2.7% / 93% |
| **0.25** | **no (default)** | **65% / 0.3% / 98.5%** | **67% / 2.7% / 93%** |

Pilot, same rows in order: hairnet 80/17/56, 49/0.8/94, 82/14/61, 59/1.4/92; gloves 41/0.9/96
and 57/1.8/94. Counting every copy, the full model's bold row was 52/0.2/99 and 60/3.7/94.

How to read it:
- **Hairnet with the rule off:** 98.5% of flags are right, and one check catches about two-thirds
  of the people without a hairnet (pilot 59%). The live system checks every second, so someone
  without a hairnet for minutes gets many chances to be caught. How often 3 failing checks in a
  row actually happen has to be measured on video (P4).
- **Hairnet absence rule:** false alarms halved against the pilot (14% → 6.5% of people with a
  hairnet), but about 1 flag in 5 is still wrong. That is far from the plan's 95% precision, so it
  stays **off**.
- **Gloves:** 93% precision; a single check catches two-thirds of bare hands (pilot 57%).
- **Defaults since 2026-12-09:** `KPPE_PPE_CONF=0.25`, `KPPE_HAIRNET_ABSENCE_COUNTS=false` (bold
  row). Before that the defaults were 0.35 with the rule on.
- **Against the plan's targets** (which are for site footage, so this is only indicative):
  precision passes for both items (hairnet 98.5% vs ≥ 95%, gloves 93% vs ≥ 90%); recall does not
  (65% vs ≥ 90%, 67% vs ≥ 85%). Public photos have taken the model this far; the rest needs site
  footage (P3).
- **Small numbers:** 103 people without a hairnet and 235 bare-handed people, so each catch
  rate is good to about ±6–9 points.
- **Coverage:** 1,414 of the 3,301 labelled hairnet/glove boxes (43%) belong to no detected person.
  This depends on the person detector, not on this model.

**In the app** (2026-12-09), with the new defaults, on the same test-split kitchen video as the
pilot (camera `Frame_12_802`, a scene the model never trained on; 252 frames at 4 fps, looped 3
times). Zones: hairnet on the whole floor, gloves at the prep table and the side counter.
- **6 violations, all no gloves at the prep table, all correct.** Each snapshot shows a cook
  handling food bare-handed, with `no_glove` detections of 0.52–0.70 on the hand boxes (the pilot
  gave 0.50–0.53).
- **No hairnet violations**, which is correct: the hairnets were detected on the heads (about 0.7–0.8).
  The video's labels have 526 `hairnet` and 9 `no_hairnet`.
- The 6 are the same few cooks: track ids change on every loop and on this clip's skipped frames,
  so each new id is logged again.
- **Speed:** a check with 1–3 people takes about 100 ms on the GTX 1660 (25–112 ms), well inside
  the 1-second check interval.

### Pilot model (2026-12-07)

YOLO11n from COCO weights; 36% of train (6,021 images); 10 epochs; batch 16; `amp=False`; 1.87 h
on the GTX 1660. Validation mAP rose every epoch (0.19 → 0.47), so it was **far from converged**.

Test split (held out, leak-free; every image, copies included, as scored on 2026-12-07),
boxes:

| Class | Precision | Recall | mAP50 |
|---|---|---|---|
| hairnet | 0.72 | 0.71 | 0.77 |
| no_hairnet | 0.38 | 0.29 | 0.24 |
| glove | 0.58 | 0.55 | 0.56 |
| no_glove | 0.52 | 0.38 | 0.36 |
| all 7 | 0.56 | 0.49 | 0.49 |

**Per person** (`evaluate.py`): runs the app's own pipeline (person detector → pose → head/hands →
`assess_person`) on each test image, with the labelled boxes as ground truth for that person. One
image is one check. The live system needs 3 failing checks in a row, so live false alarms will be
lower. The table covers the 815 people with a labelled head and 916 with labelled hands (every
image, copies included; the pilot's one-copy rows are under the full model above).

| Threshold | Hairnet absence counts | Hairnet: catch / false alarm / precision | Gloves: catch / false alarm / precision |
|---|---|---|---|
| 0.35 | yes (old default) | 78% / **16%** / 59% | 39% / 1.4% / 96% |
| 0.35 | no | 34% / 0.5% / 96% | 39% / 1.4% / 96% |
| 0.25 | yes | 80% / **13%** / 64% | 56% / 3.3% / 94% |
| **0.25** | **no** | 45% / 1.4% / 90% | 56% / 3.3% / 94% |

How to read it:
- **Gloves:** precise (94–96% of flags are right) but misses many bare hands per check.
- **Hairnet absence rule:** with this model, "visible head, no hairnet seen" wrongly fails 13–16%
  of people who *are* wearing one, far too noisy for staff.
- **Recommended settings:** `KPPE_PPE_CONF=0.25` and `KPPE_HAIRNET_ABSENCE_COUNTS=false`
  (bold row). Keep the absence rule off until a model's hairnet recall earns it.
- **Coverage:** 2,196 of the 4,950 labelled hairnet/glove boxes (44%) belong to no detected
  person. Those are hand close-ups and cut-off people, which a person-first pipeline can't use.

**In the app** with the recommended settings, on a kitchen CCTV video from the test split (camera
`Frame_12_802`, a scene the model never trained on; 252 frames at 4 fps):
- Cooks working bare-handed at the prep table were confirmed for **no gloves**. The snapshots show
  the hand boxes on the food-handling hands, with a `no_glove` detection (0.50–0.53) on them.
- Hairnets showed *on*; no hairnet violations were logged.
- This matches the video's labels: 621 `no_glove` / 77 `glove`, 526 `hairnet` / 9 `no_hairnet`.
- Track ids change often on this clip (non-consecutive frames), so the same cook is logged again
  under each new id.
- Fixed along the way: once its message cleared, the Live warning banner stayed on screen as an
  empty blue bar, because `.banner { display: flex }` overrode the `hidden` attribute. A global
  `[hidden] { display: none !important }` rule in `api/ui.py` fixes it, checked in the browser.

## Site fine-tuning (P3)

The public-data model barely worked on our own camera: on held-back site photos, `ppe.pt` caught
0% of missing hairnets and 3% of bare hands. Fine-tuning on a few minutes of staged clips from the
kitchen's own camera fixed most of that.

```
python -m kitchen_ppe.training.record --clip G                      # one clip, one known state, ~3.5 min
python -m kitchen_ppe.training.autolabel --session 2026-12-09 --clip G=glove --clip B=no_glove
python -m kitchen_ppe.training.review --session 2026-12-09          # check boxes at http://127.0.0.1:8310
python -m kitchen_ppe.training.finetune --session 2026-12-09        # -> kitchen_ppe/models/ppe_site.pt
python -m kitchen_ppe.training.evaluate --model kitchen_ppe/models/ppe_site.pt --data kitchen_ppe/training/site/dataset --split val --with-copies
```

How it works:
1. **Record** (`record.py`). Each clip has one known state, for example gloves on (`G`) or bare
   hands (`B`). It records the camera's main stream (2560 × 1440) and saves a JPEG every 0.5 s.
   **Record only people who have agreed to it.** Footage stays local, under
   `kitchen_ppe/training/site/` (gitignored).
2. **Auto-label** (`autolabel.py`). Because each clip's state is known, no box is drawn by hand.
   The person detector and the pose model find each person, their hands and a full-head box. Each
   box is snapped to the PPE model's own box where they overlap, and labelled with the clip's
   state: `--clip CLIP=hand_class[:head_class]`, for example `H1=glove:hairnet`. Near-identical
   frames are skipped, and so are heads cut off by the frame edge. `--heads-only` re-labels the
   heads of a labelled clip and keeps its hands.
3. **Review** (`review.py`). A page that shows every frame with its boxes. Click a box to remove
   it, press Enter or → to keep the frame, D to drop it, ← to go back. Decisions go to
   `review.json` in the session folder.
4. **Fine-tune** (`finetune.py`). Validation is the last 20% of each clip by time (or a whole
   `--holdout` session recorded at another time). Training is the rest, repeated 3 times, mixed
   with 3,000 public training images so the model doesn't forget what it already knew. AdamW,
   learning rate 0.0005, 20 epochs by default. The best epoch is copied to `--out`.
5. **Score** (`evaluate.py --data`). The same per-person scoring as for the public model, on the
   site validation photos.

### Test kitchen, 2026-12-09

Four clips of one person, recorded on the test kitchen's camera on the afternoon of 2026-12-09:

| Clip | Hands | Head | Frames labelled |
|---|---|---|---|
| G | gloves | bare | 223 |
| B | bare | bare | 200 |
| H1 | gloves | hairnet | 167 |
| H2 | bare | hairnet | 202 |

After review: 619 training photos and 157 validation photos. Training boxes: 434 gloved hands,
426 bare hands, 238 hairnets, 294 bare heads.

Two fine-tunes, each starting from the one before:
- `ppe_site.pt`: from `ppe.pt` on G and B (gloves).
- `ppe_site_hn.pt`: from `ppe_site.pt` on all four clips, 15 epochs, about 2.2 h on the GTX 1660.
  The best epoch was 10 (validation mAP50-95 0.340, site and public photos together). Because the
  gloves clips stay in the training set, it keeps improving on gloves rather than forgetting them.

**Per person, site validation photos** (157 people, 53 without a hairnet, 65 with a bare hand):

| Model | Hairnet: catch / false alarm | Gloves: catch / false alarm / precision |
|---|---|---|
| `ppe.pt` | 0% / 0% | 3.1% / 0% / 100% |
| `ppe_site.pt` | 11.3% / 0% | 67.7% / 3.2% / 95.7% |
| **`ppe_site_hn.pt`** | **98.1% / 0%** | **78.5% / 0% / 100%** |

**Per person, public test split** (one copy per picture, as in [Full model](#full-model-ppept-2026-12-09)):

| Model | Hairnet: catch / false alarm / precision | Gloves: catch / false alarm / precision |
|---|---|---|
| `ppe.pt` | 65.0% / 0.3% / 98.5% | 67.2% / 2.7% / 92.9% |
| `ppe_site.pt` | 65.0% / 0.0% / 100% | 65.5% / 3.2% / 91.7% |
| **`ppe_site_hn.pt`** | **63.1% / 0.0% / 100%** | **62.6% / 2.3% / 93.6%** |

On public photos the fine-tunes lose 2–5 points of catch rate. That is the cost of tuning to one
kitchen.

**Live, in the app:**
- `ppe_site.pt` (2026-12-09): all 4 gloves alerts were real bare hands. 25 s with gloves on gave
  no gloves alert.
- `ppe_site_hn.pt` (2026-12-10): 11 alerts in a staged test, all correct when checked against
  their snapshots: 6 for a bare head (from the front, the side, behind and bent over the sink) and
  5 for a bare hand. A further manual test, putting the hairnet and gloves on and off, was
  reported as working well; it was not logged. At the sink the hands were mostly hidden; the app reported "can't tell" there rather than
  guessing.

**Limits:** one kitchen, one person, one afternoon's light, staged clips. The validation photos
come from the same clips as the training photos, so the site scores are optimistic. The next step
is clips from other days, other light and other staff, scored with `--holdout`.

## API

| Route | |
|---|---|
| `GET /api/ppe/status` | on/off and why, model classes, `detectable_items`, `pose` + `pose_note`, counters, and `live.people`: per person `requires`, `status` per item, `hands`, `streak`, head/hand boxes |
| `GET /api/people` | tracked people: `track_id`, `box`, `zones`, `requires`, plus `frame` size |
| `GET/POST /api/zones`, `PATCH/DELETE /api/zones/{id}` | zones; `requires` is a list of `hairnet`, `gloves` |
| `GET /api/violations?status=&item=&window=today&limit=` | `{count, violations}` |
| `GET /api/violations/summary` | today's `total`, `by_status`, `by_item` |
| `GET /api/violations/{id}/snapshot` | evidence JPEG |
| `POST /api/violations/{id}` | `{"status": "open" \| "ack" \| "closed" \| "false_alarm"}` |
| `GET /api/status`, `/live.mjpg`, `/live/frame.jpg`, `/live/annotated.mjpg`, `POST /api/reconnect` | camera |

## Layout

```
kitchen_ppe/backend/
  config.py, logger.py      process settings (KPPE_* env vars, configs/.env), credential-redacting logs
  main.py                   wiring: camera -> person tracker -> PPE monitor -> violations -> API
  cameras/                  copied from garment_cv unchanged (connect, reconnect, file pacing, frame_hooks)
  detection/                PersonTracker - COCO YOLO11n `person` only, BoT-SORT, zone placement, `listeners`
  zones/                    JSON zone store with `requires`; resolver: hairnet by feet, gloves by hands
  ppe/
    regions.py              keypoints -> head box and hands; matching pose detections to tracked people
    compliance.py           per-person decisions + ViolationTracker (pure logic, no model)
    monitor.py              the check loop: models, decisions, confirmation, snapshots
    models.py               thin Ultralytics adapters (PPE detector, pose) - fakes stand in for them in tests
    config.py               the settings above
  database/, violations/    SQLite (one connection, one lock) and the violation review store
  api/                      routes, status page, zone editor, dashboard (design system copied from garment_cv)
kitchen_ppe/training/
  prepare_dataset.py        Kitchen Hygiene Gear zip -> leak-free YOLO dataset (copies, scenes, polygons)
  train.py                  YOLO11n training (--pilot for the 1660 subset run), test-split scores
  evaluate.py               per-person scoring with the app's own pipeline
  unique.py                 one copy per picture of a split, for scoring (+ box scores with --model)
  record.py                 site clips from the camera's main stream, one known state per clip
  autolabel.py              pose + PPE model -> hand and head boxes labelled with the clip's state
  review.py                 browser page to remove wrong boxes and drop frames (port 8310)
  finetune.py               site + public mix -> fine-tuned model (ppe_site*.pt)
  datasets/, runs/, site/   gitignored (site/ holds the recorded footage)
```

## Tests

```
python -m unittest discover -s kitchen_ppe/tests -t .
```

99 tests:
- **P0:** zones, violation store, person tracker (including a real `yolo11n.pt` load), and the
  full API against a synthetic video.
- **Rules:** head/hand geometry including the back-of-head estimate, pose matching, every hairnet
  and glove decision including all the "can't tell" cases, dataset class spellings, confirmation,
  cooldown and reset.
- **Monitor, end to end with fake models:** startup refusals and reasons; a missing hairnet
  confirmed on the 3rd check with a decodable snapshot and then cooldown; a hairnet worn never
  alerts; a bare hand over the prep table gives a gloves violation in the right zone; no gloves
  required when no wrist is over the table, even though the old band rule would have said so;
  hidden hands never alert; both items in one violation; and the worker thread's scheduling.
- **Training:** label rows and polygons, the rotation/flip-proof hash, copy and scene linking,
  same-name and video rules, scene balancing, an end-to-end prep of a small zip (a byte-identical
  test/train pair, a video split frame by frame), the one-copy-per-picture filter (no chains, video
  frames and plain backgrounds not matched on their hash), and the per-person scoring helpers.

**Checked in the browser (2026-12-07)** on the GTX 1660, with a clip made from the ultralytics
`bus.jpg` sample:
- **Without a PPE model:** the Live banner and the status page give the reason; the people list
  shows what each person would need.
- **On-path smoke test:** the Phase 14 construction model (it has `gloves`/`no_gloves` classes),
  without pose. The monitor started as gloves-only, about 41 ms per check. The people at the
  "prep table" zone (bare-handed in the photo) were confirmed for *no gloves*, logged with
  snapshots in the right zone and shown red on the overlay; hairnet showed *can't tell*. This
  proves the path works, not accuracy: that model's bare-hand recall is 5%.
- **With the real pose model** (`yolo11n-pose.pt`, 25 ms per frame):
  - On `bus.jpg`, head boxes sat on the hair and face for the two people facing the camera, and
    hand boxes sat on their visible hands, including crossed arms. The two people cut off at the
    frame edges got no head and no hands, so their hairnet is *can't tell*, which is correct.
  - In the app, the warning text cleared, the head and hand boxes were drawn on the Live
    view, and the person at the prep table was confirmed for *no gloves* from the specific bare
    hand (left: missing, right: can't tell). The snapshot showed the head, the hand and the
    `no_gloves` evidence box. About 91 ms per full check (pose + PPE model + decisions).
  - **Seen imprecision:** for an arm hanging at the side, one hand box landed at the hip, above the
    real hand. Hand placement needs measuring on real kitchen footage (P3).

## Next

- **Confirmed alerts on video:** replay the test split's whole video scenes through the
  3-checks-in-a-row rule, and count how many people without a hairnet or gloves end up with an
  alert, and how many false alerts appear. This is the nearest stand-in for the pilot's "false
  alarms per camera per shift" before site footage exists.
- **P3, more site footage:** the test-kitchen fine-tune works on that kitchen's afternoon clips.
  Record the same four clips on other days, in other light and with other staff, score them with
  `finetune --holdout`, then fine-tune on everything. Then do the same at 2–3 real kitchens (needs
  kitchen access).
- **Licensing** (plan §2): Ultralytics is AGPL-3.0. A model shipped commercially needs an
  Ultralytics Enterprise licence or an Apache-2.0 detector (RF-DETR, D-FINE). Decide before P3,
  since the choice changes what gets fine-tuned.
- **Pose accuracy on kitchen footage:** overhead angles, people close together at a line, hands
  inside containers. Part of P3.
- **Policy:** is a chef's cap acceptable instead of a hairnet? The model would need a `cap` class.
