# Kitchen PPE (hairnet + gloves) — analysis and build plan

Status: written 2026-12-07, updated 2026-12-10. **P0, P1 and P2 are built; P3 has started.** The baseline model is trained on the cleaned public dataset and scored per person (results in [`kitchen_ppe/README.md`](../kitchen_ppe/README.md#training-p1)): it meets the precision targets but not the recall targets. P3 tooling (record, auto-label, review, fine-tune) is built and was used on one test kitchen: the fine-tuned model catches 98% of missing hairnets and 78.5% of bare hands on held-back photos from the same afternoon, with no false alarms ([results](../kitchen_ppe/README.md#site-fine-tuning-p3)). Footage from other days and real kitchens, and the P4 pilot, are still to do; real kitchens need access.
Goal: a product that watches kitchen cameras and flags any person who is **not wearing a hairnet**
(anywhere in the kitchen) or **not wearing gloves** (where food is handled), with an evidence
snapshot for every alert. Masks, aprons, beard nets and hand-wash checks are later additions.

---

## 1. What we already have, and what it means for this product

The repo already contains most of the plumbing. The missing part is the model.

| Existing piece | Where | Reuse for kitchen PPE |
|---|---|---|
| Camera connect/reconnect, RTSP/webcam/file, frame hooks | `garment_cv/backend/cameras/` | **Copy as is** |
| Person detection + BoT-SORT tracking (YOLO11n, COCO) | `garment_cv/backend/detection/` | **Copy as is** — person boxes and track ids |
| Zones (draw polygon, point-in-polygon, ground point) | `garment_cv/backend/zones/` | **Copy**, add zone types `hairnet_required`, `gloves_required` |
| PPE compliance rules: item attributed by body region, explicit `no_*` evidence, "can't tell ≠ missing", occlusion, N-check confirmation, cooldown that resets on compliance | `phase14_ppe/compliance.py` | **Copy and adapt** — this is the most valuable piece; it already solved the false-alarm problems we'll hit again |
| PPE monitor on its own thread (~1 check/s, video never waits) | `phase14_ppe/monitor.py` | **Copy and adapt** |
| Per-person decision evaluation (not just mAP) | `phase14_ppe/evaluate.py` | **Copy** — this is how we'll accept or reject a model |
| Violations with evidence snapshot, ack/close, API, live toast | `phase14_ppe/`, `phase4_events/store.py` | **Port** into the new product's SQLite store |
| SQLite store with one lock, dashboard pages, settings from env | `garment_cv/backend/database/`, `api/` | **Copy as is** |
| Training scripts tuned for the GTX 1660 (`amp=False`, `workers=2`, batch limits) | `phase14_ppe/train.py`, `garment_cv/training/` | **Copy** |
| Real-footage capture + bootstrap auto-labelling | `garment_cv/training/capture_real_footage.py`, `bootstrap_real_labels.py` | **Copy** — the site-data loop in §5 |

**What does not carry over: the model.** `phase14_ppe/models/ppe.pt` was trained on construction
PPE. It has no hairnet class, and its README measures gloves as unusable: `no_gloves` recall
**5%**, per-person glove recall **6.5%**. The cause is structural. Hands are small, often hidden,
and a whole-frame detector rarely sees "bare hand" as an object. The kitchen product must fix
this, not inherit it (§4).

**Recommended packaging:** a new standalone product, e.g. `kitchen_ppe/` on port **8300**, built by
copying `garment_cv`'s backend skeleton. This follows the repo's rule that separate products
import nothing from each other. Do not extend `phase14_ppe`: its item list, zone schema and
dashboard are construction-specific and live inside the Reality Connector dashboard process.

---

## 2. Open-source models and datasets — what exists

Short answer: **no ready-made open-source model is good enough to ship as is.** There is one good
public dataset to start from. Everything else is small, experimental, or covers only one item.

| Source | Classes | Size | License | Reported quality | Verdict |
|---|---|---|---|---|---|
| **Kitchen Hygiene Gear** (Alashrafi et al., *Sensors* 2025) — [paper](https://pmc.ncbi.nlm.nih.gov/articles/PMC12526732/), [dataset (Zenodo)](https://zenodo.org/records/16329852) | glove, no_glove, hairnet, no_hairnet, mask, no_mask, incorrect_mask | 31,371 images (kitchens, food processing, hospitals); 1.9 GB zip | **CC BY 4.0** (attribution only — commercial use OK) | YOLOv10n test split: overall mAP50 0.857. Per class, as reported: hairnet 0.954, no_hairnet 0.895, glove 0.878, no_glove 0.796 | **Best starting point.** Train our baseline on this. The numbers are on their own test split, not on our cameras. Verify the label format after download. The paper says it merges 4 Roboflow projects, and the image counts don't fully add up. |
| [SabrySalah/ppe-compliance-detection-restaurants-](https://github.com/SabrySalah/ppe-compliance-detection-restaurants-) | mask, glove, hairnet, maskoff, no_glove, no_hairnet | 3,521 images | MIT (repo); dataset license not stated | None reported | Extra training data if the dataset license checks out. Don't use its weights. |
| [yo-dhav/kitchen-visual-safety-assistant](https://github.com/yo-dhav/kitchen-visual-safety-assistant) (uses `agts/hairnet` v1, CC BY 4.0) | hairnet / no_hairnet | ~2.1k images | Code AGPL-3.0, data CC BY 4.0 | mAP50 74.7%, precision 79.4%, recall 69.2% | Hairnet only, student project. Weaker than the above. Useful data only. |
| [IEEE DataPort — cheese plant PPE](https://ieee-dataport.org/documents/personal-protective-equipment-dataset-industrial-cheese-production-environment-hairnets) | cofia (hairnet), guante (glove), mascarilla (mask) | 153 MB, count not stated | CC BY 4.0, login needed | None | Good real food-plant footage, but **positives only** (no `no_*` classes). Useful to diversify hairnet and glove appearance. |
| Roboflow Universe glove datasets, e.g. [glove/no_glove](https://universe.roboflow.com/ombakale/gloves-detection-49e30), [~14k glove set](https://universe.roboflow.com/glovedetecting/glove_detection-14k1r/dataset/1), [Kitchen-PPE 7.6k](https://universe.roboflow.com/jeans-workspace-6mdhi/kitchen-ppe) | varies | varies | Mostly listed CC BY 4.0; some are restricted (DataCluster Labs) | Mostly unreported | Hard-example top-ups. **Check each license page before use** (they blocked automated reading, so these are unverified). |
| Our own `phase14_ppe/models/ppe.pt` | construction PPE | — | AGPL (Ultralytics data) | no_gloves recall 5% | Not usable for kitchens. |
| **Zero-shot open-vocabulary** detectors (YOLO-World, Grounding DINO, OWLv2) | any text prompt | — | Mostly Apache-2.0 | No published hairnet results found. The ZELF ensemble reached only **0.355 mAP50 on gloves** ([paper](https://pure.kfupm.edu.sa/en/publications/zelf-a-zero-shot-ensemble-learning-framework-for-ppe-detection-in/)) | **Don't deploy.** Use them only to **pre-label** our own footage for human review (§5). |
| Vision-language models (Florence-2, Qwen2.5-VL, …) | free-text questions | — | various | — | Too slow for live use. Optional later: a second opinion on each violation snapshot to cut false alarms. |

### Licensing — a business decision to make now

- The datasets above are CC BY 4.0, so commercial use is fine with attribution.
- **Ultralytics (YOLO11, the training and inference library this whole repo uses) is AGPL-3.0.**
  Selling a closed-source product built on it needs an **Ultralytics Enterprise license**. The
  alternative is moving detection to an Apache-2.0 model family (RF-DETR, D-FINE, RT-DETR,
  YOLOX). This already applies to SKIT AI Vision. Decide once for all products, before a customer
  contract.

---

## 3. Why kitchens are harder than construction sites

Plan the data collection around these from day one:

- **Hairnets are thin, often white or transparent.** They are low-contrast on grey or blond hair
  and nearly invisible at distance. They can sit under a chef's cap, or a cap can sit alone
  (policy: is a cap acceptable?). Beard nets come later.
- **Gloves:** blue/black nitrile is easy. **Clear vinyl/poly gloves are very hard**, and
  beige/white latex looks like skin. Hands are small, move fast (motion blur), and are often
  hidden by pans, food, counters or the body.
- **Camera angle:** kitchen cameras are usually high, looking down. That's good for heads
  (hairnet) and bad for hands. Hands at a prep table are seen from above or behind.
- **Environment:** steam, glare from stainless steel, bright mixed lighting, people close
  together on a line (occlusion), uniforms all the same colour.
- **Policy is per zone:** a hairnet is needed in the whole kitchen. Gloves are needed only for
  ready-to-eat food prep, not at the dishwasher or the stove. So the glove rule must key on
  **hands over a prep table**, not on where the feet stand.

---

## 4. Recommended architecture — person → head/hand crops → decision

The key change from Phase 14: **don't ask one whole-frame detector to find bare hands.** Use a
pose model to locate each tracked person's head and hands, then judge those regions directly.
Every visible hand then gets an explicit gloved/bare answer, which removes Phase 14's "gloves
only fail on an explicit `no_gloves` box" weakness.

```
camera frame
  │
  ├─ person detector + BoT-SORT  (yolo11n, COCO)          → track id, person box   [existing]
  ├─ pose model (yolo11n-pose, COCO keypoints)            → head box from nose/eyes/ears,
  │                                                          hand boxes from wrist + elbow→wrist direction
  │
  ├─ Stage A — kitchen PPE detector (whole frame, 640 px)  → hairnet / no_hairnet / glove / no_glove (+ mask later)
  │     trained on Kitchen Hygiene Gear + our footage
  │
  ├─ Stage B — crop classifiers (v1.1, once site data exists)
  │     head crop 160 px  → hairnet | cap | cap+hairnet | bare | not_visible
  │     hand crop 128 px  → gloved | bare | not_visible
  │
  └─ compliance engine (adapted phase14 compliance.py)
        per person, per required item: worn | missing | unknown
        hairnet: required if the person's feet are in a hairnet zone; absence counts as evidence
                 only when the head is clearly visible (size, not cut off, not occluded)
        gloves:  required if a WRIST keypoint is inside a gloves_required (prep-table) polygon;
                 judged per visible hand; a hidden hand is `unknown`, never `missing`
        → N consecutive failing checks → violation + snapshot (+ cooldown that resets on compliance)
```

Why the two stages:
- Stage A alone is shippable from public data in about two weeks. It is our **v1**.
- Stage B fixes small/far heads and hands. Upscaled crops are far easier than tiny boxes in a
  640 px frame. **Labelling is also much cheaper**: one click per crop instead of drawing boxes,
  and the pose model cuts the crops automatically. Stage A and Stage B are combined, and the
  more confident one wins. Per-person evaluation decides whether B earns its place.

**Compute (GTX 1660, measured basis):** Phase 14 measured **13 ms per PPE check**. Person + pose
+ PPE at 1 check/s per camera should fit several cameras on one 1660. That is an estimate:
**measure it** before quoting camera counts to a client. A site with 10+ cameras likely needs an
RTX 3060/4060-class GPU, or a Jetson Orin per few cameras.

---

## 5. How to train the model

### Step 1 — Baseline from public data (v1 model)
1. Download Kitchen Hygiene Gear (1.9 GB, CC BY 4.0). Add SabrySalah, IEEE cheese and the
   hairnet set only after checking licenses. Harmonise the classes to
   `hairnet, no_hairnet, glove, no_glove` (+ `mask, no_mask` kept for later). Map `cofia→hairnet`
   and `guante→glove`. **De-duplicate across sources** (the same Roboflow images appear in
   several) before splitting, or the test score will be inflated.
2. Train YOLO11n (then YOLO11s) at 640, starting from COCO weights. Use the existing 1660
   settings: `amp=False`, `workers=2`, batch 8–16.
3. **Train time:** Construction-PPE (1.1k images) took about 2.2 min/epoch on the 1660. About 25k
   training images is roughly 20× that: **~45 min/epoch, ~2 days for 60 epochs.** Rent a cloud
   GPU (a T4/A10 runs at a few dollars an hour) for this step, or train on a 5–8k image subset
   first to validate the pipeline locally.
4. Score with the copied `evaluate.py`, **per-person decisions**, not just mAP.

**Done so far (2026-12-07):** `kitchen_ppe/training/` holds the prep, training and per-person
evaluation scripts. What the download turned out to need:
- **The published splits leak.** The same photo sits in train and test as Roboflow augmentations
  (rotated, flipped, sheared, noise, cutout). Frames of the same video, and of the same fixed CCTV
  camera across videos, are spread over all three splits. Prep links images by a rotation/flip-proof
  image hash, by source name and by video, then keeps every linked group in one split. One copy is
  kept of each photo; all frames of a camera scene are kept. Result: train 16,724 / valid 2,547 /
  test 2,819, from 25,213 / 3,130 / 3,028. The paper's 0.857 mAP50 was measured on the leaky split.
- **Pilot** (YOLO11n, 36% of train, 10 epochs, 1.9 h on the 1660): test mAP50 0.49. Per person,
  gloves are precise but miss many bare hands; hairnet "absence counts" gives too many false alarms
  with this model. The model is far from converged.
- **Full model (2026-12-09)** (YOLO11n, all 16,724 train images, 60 epochs, ~29 h on the 1660, so
  the cloud GPU wasn't needed). Scored with one copy per picture: prep keeps camera scenes whole,
  and with them the dataset's augmented copies of their frames, 27% of the test split. Test mAP50
  0.70 (pilot 0.51); `no_hairnet` 0.27 → 0.56, `no_glove` 0.32 → 0.55. Per person at conf 0.25
  with the absence rule off: hairnet 98.5% precision / 65% catch per check, gloves 93% / 67%.
  Precision meets the targets below; recall doesn't, which is what Step 2 is for. The absence rule
  halved its false alarms but is still too noisy (78% precision), so it stays off.

### Step 2 — Our own footage (this is what makes it production-grade)
Public datasets are web photos at eye level. Our cameras look down at a real kitchen. Phase 14
and garment_cv both showed that public-data models drop sharply on our own cameras.
1. **Capture** at 2–3 real kitchens, with the cameras at their final mounting positions:
   morning, evening and night shifts, and steam/busy periods.
2. **Staged sessions** (with consent): the same people with and without a hairnet, with a cap,
   with cap+hairnet. Gloves in blue, black, white latex, **clear vinyl**, and bare hands. Cover
   different hair colours and skin tones.
3. **Sample** one frame every 2–3 s and drop near-duplicates. Target **3–5k labelled frames**
   for Stage A, and **10k+ head/hand crops** for Stage B (crops are cheap).
4. **Pre-label automatically**: the baseline model + Grounding DINO/YOLO-World prompts
   ("hairnet", "disposable glove", "bare hand"). The pose model generates crops.
   **People review everything** in CVAT or Label Studio (both free, self-hosted). Never train on
   unreviewed pseudo-labels: the zero-shot glove numbers above show why.
5. **Split by day and by kitchen, not by frame.** The test set must be a day/kitchen the model
   never saw, or the score is meaningless.
6. Fine-tune from the Step 1 weights on public + site data.

### Step 3 — Continuous improvement loop (after go-live)
Every violation already stores a snapshot, and reviewers ack or close them. Add a "false alarm"
button. False alarms become hard negatives, and confirmed misses become hard positives. Retrain
monthly. This is the cheapest source of exactly the data the model gets wrong.

### Acceptance targets (per-person decisions, held-out site footage)
| Item | Precision | Recall | Notes |
|---|---|---|---|
| Hairnet | ≥ 95% | ≥ 90% | Low false alarms matter most. Staff ignore a noisy system. |
| Gloves — coloured (blue/black nitrile) | ≥ 90% | ≥ 85% | |
| Gloves — clear vinyl / skin-tone latex | measure first | — | **Don't promise** until measured. May need a site policy of coloured gloves only, which many HACCP programmes already prefer. |
| End-to-end | ≤ 2 false alarms per camera per shift | alert within ~3–5 s | Verify on a 2-week pilot |

---

## 6. Build phases

| # | Scope | Depends on | Rough size |
|---|---|---|---|
| **P0** | Scaffold `kitchen_ppe/` from garment_cv: camera, person tracking, zones (`hairnet_required`, `gloves_required` prep-table polygons), SQLite, dashboard shell | — | 3–4 days |
| **P1** | Baseline detector on Kitchen Hygiene Gear (cloud GPU), dataset harmonise/dedupe script, per-person `evaluate.py` | dataset download | 1 week |
| **P2** | Pose model for head/hand regions, adapted compliance engine (wrist-in-prep-zone rule, per-hand judgement, unknown states), violations + snapshots + Safety page + toast, test video like Phase 14's `make_test_video.py`, unit tests on synthetic boxes | P0, P1 | 1–1.5 weeks |
| **P3** | Site data: capture, staged sessions, pre-label, review, fine-tune Stage A, train Stage B crop classifiers, re-evaluate on held-out site days | access to a real kitchen | 2–4 weeks (labelling-bound) |
| **P4** | Pilot at one kitchen for 2 weeks: false-alarm rate per shift, latency, GPU load per camera; tune `CONFIRM_CHECKS` and thresholds | P2, P3 | 2 weeks |
| Later | Masks, aprons, beard nets; hand-wash compliance across two cameras ([plan](HANDWASH_TRACKING_PLAN.md)); "glove change after touching phone/face/raw meat"; HACCP shift reports; Odoo bridge like garment_cv | — | — |

P0 and P1 can run in parallel.

---

## 7. Decisions needed from you

1. **Product name / package**: new standalone `kitchen_ppe/` (recommended) vs. a mode inside SKIT AI Vision.
2. **Licensing**: Ultralytics Enterprise license vs. moving to an Apache-2.0 detector (RF-DETR / D-FINE).
3. **Kitchen access** for footage and a pilot. This gates P3/P4 and therefore production accuracy.
4. **Policy**: is a chef's cap alone acceptable instead of a hairnet? Are clear gloves in scope,
   or do we require coloured gloves?
5. **Cloud GPU budget** for the baseline training run (a few dollars an hour, ~1–2 days), vs.
   training a subset locally on the 1660.
6. **Privacy**: no face recognition by default (alerts identify a track, zone and snapshot). Add
   worker identity only if the client asks and consents.
