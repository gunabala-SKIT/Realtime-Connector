"""Score a PPE model the way the product uses it: per person, per item (plan §5, step 2).

    python -m kitchen_ppe.training.evaluate                      # ppe.pt, app defaults, one copy per picture
    python -m kitchen_ppe.training.evaluate --conf 0.35 --absence --with-copies

mAP says how well boxes are drawn; it doesn't say how often a person is wrongly flagged. This runs
the app's own pipeline on each labelled test image: COCO person detector -> pose -> head/hands
(regions.py) -> assess_person (compliance.py), once with the model's detections and once with the
dataset's labelled boxes as if they were perfect detections. The labelled run is the ground truth
per person and item:

  missing      a labelled bare head / bare hand at that person's head / hands  -> should be flagged
  worn         a labelled hairnet / glove there                                 -> should pass
  (otherwise)  nothing labelled there: not scored

and the model's run is judged with the app's failing rule (failing_items: missing, or for the
hairnet, a visible head with no hairnet seen). Reported per item:

  catch rate   of the people who should be flagged, how many the model flags (violation recall)
  false alarm  of the people wearing it, how many the model flags anyway
  precision    of the people the model flags, how many really are missing it
  decided      share of scored people the model gives a verdict on at all (not "can't tell")

By default each picture is scored once: the split's augmented copies of a picture (rotated,
flipped, noisy - see unique.py) are left out. --with-copies scores every image, as before 2026-12-09.

One image = one check, so this is stricter than the live system, which needs 3 failing checks in a
row (KPPE_CONFIRM_CHECKS) before logging anything. Also reported: how many labelled boxes belong to
no detected person (hand close-ups, people too small or cut off), the part of the dataset the
person-first pipeline can't use at all.
"""
from __future__ import annotations

import argparse
import collections
import time
from pathlib import Path

import cv2

from kitchen_ppe.backend.ppe.compliance import (MISSING, WORN, Detection, assess_person, failing_items,
                                                item_of)
from kitchen_ppe.backend.ppe.models import UltralyticsPose, UltralyticsPPE
from kitchen_ppe.backend.ppe.regions import body_parts, match_poses

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
DATA = HERE / "datasets" / "kitchen-hygiene-gear"
ITEMS = ("hairnet", "gloves")


def labelled(label_path: Path, names: list[str], w: int, h: int) -> list[Detection]:
    out = []
    if not label_path.exists():
        return out
    for line in label_path.read_text(encoding="utf-8").splitlines():
        p = line.split()
        if len(p) != 5:
            continue
        c, cx, cy, bw, bh = int(p[0]), *map(float, p[1:])
        out.append(Detection(cls=names[c], conf=1.0,
                             box=((cx - bw / 2) * w, (cy - bh / 2) * h, (cx + bw / 2) * w, (cy + bh / 2) * h)))
    return out


def _belongs(det: Detection, person) -> bool:
    x, y = (det.box[0] + det.box[2]) / 2, (det.box[1] + det.box[3]) / 2
    pw, ph = person[2] - person[0], person[3] - person[1]
    return person[0] - 0.25 * pw <= x <= person[2] + 0.25 * pw and person[1] - 0.1 * ph <= y <= person[3]


class Score:
    def __init__(self) -> None:
        self.c = collections.Counter()   # (truth, verdict) -> people; verdict in fail / pass / none

    def add(self, truth: str, verdict: str) -> None:
        self.c[(truth, verdict)] += 1

    def row(self) -> dict[str, float | int]:
        c = self.c
        miss = sum(c[("missing", v)] for v in ("fail", "pass", "none"))
        worn = sum(c[("worn", v)] for v in ("fail", "pass", "none"))
        flagged = c[("missing", "fail")] + c[("worn", "fail")]
        decided = sum(v for (t, verdict), v in c.items() if verdict != "none")
        div = lambda a, b: a / b if b else float("nan")
        return {"missing": miss, "worn": worn, "catch": div(c[("missing", "fail")], miss),
                "false_alarm": div(c[("worn", "fail")], worn), "precision": div(c[("missing", "fail")], flagged),
                "decided": div(decided, miss + worn)}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default=str(REPO / "kitchen_ppe" / "models" / "ppe.pt"))
    ap.add_argument("--person-model", default=str(REPO / "yolo11n.pt"))
    ap.add_argument("--pose-model", default=str(REPO / "yolo11n-pose.pt"))
    ap.add_argument("--split", default="test")
    ap.add_argument("--data", type=Path, default=DATA,
                    help="dataset root with <split>/images, <split>/labels and kitchen-ppe.yaml (e.g. site/dataset)")
    ap.add_argument("--conf", type=float, default=0.25, help="PPE detector confidence (KPPE_PPE_CONF)")
    ap.add_argument("--person-conf", type=float, default=0.4)
    ap.add_argument("--kp-conf", type=float, default=0.5)
    ap.add_argument("--min-person-px", type=int, default=80)
    ap.add_argument("--absence", action="store_true",
                    help="a visible head with no hairnet seen fails (KPPE_HAIRNET_ABSENCE_COUNTS=true)")
    ap.add_argument("--with-copies", action="store_true",
                    help="score every image, including the split's augmented copies of a picture")
    ap.add_argument("--limit", type=int, default=0, help="only the first N images (0 = all)")
    ap.add_argument("--device", default=None)
    args = ap.parse_args()

    import yaml
    from ultralytics import YOLO

    names_map = yaml.safe_load((args.data / "kitchen-ppe.yaml").read_text(encoding="utf-8"))["names"]
    names = [names_map[k] for k in sorted(names_map)]
    ppe = UltralyticsPPE(args.model, args.device, args.conf, 640)
    pose = UltralyticsPose(args.pose_model, args.device, 0.4, 640)
    persons = YOLO(args.person_model)

    if args.with_copies:
        images = sorted((args.data / args.split / "images").iterdir())
    else:
        from kitchen_ppe.training.unique import unique_images
        images, total = unique_images(args.split, args.data)
        print(f"{args.split}: {len(images)} of {total} images, one copy per picture")
    if args.limit:
        images = images[: args.limit]
    scores = {i: Score() for i in ITEMS}
    stats = collections.Counter()
    t0 = time.time()
    for n, img_path in enumerate(images, 1):
        frame = cv2.imread(str(img_path))
        if frame is None:
            stats["unreadable"] += 1
            continue
        h, w = frame.shape[:2]
        truth = [d for d in labelled(args.data / args.split / "labels" / f"{img_path.stem}.txt", names, w, h)
                 if item_of(d.cls)]
        r = persons.predict(frame, classes=[0], conf=args.person_conf, device=args.device, verbose=False)[0]
        people = [tuple(map(float, b)) for b in r.boxes.xyxy.tolist()] if r.boxes is not None else []
        preds = ppe.detect(frame)
        poses = pose.estimate(frame)
        stats["images"] += 1
        stats["people"] += len(people)
        stats["labelled_boxes"] += len(truth)
        stats["orphan_boxes"] += sum(1 for d in truth if not any(_belongs(d, p) for p in people))
        if not people:
            stats["images_without_people"] += 1
        for person, ps in zip(people, match_poses(people, poses)):
            parts = body_parts(ps, args.kp_conf) if ps is not None else None
            stats["people_with_pose"] += ps is not None
            others = [o for o in people if o is not person]
            gt = assess_person(person, parts, truth, ITEMS, args.min_person_px, others).status
            pr = assess_person(person, parts, preds, ITEMS, args.min_person_px, others).status
            fail, ok = failing_items(pr, frozenset({"hairnet"}) if args.absence else frozenset())
            for item in ITEMS:
                if gt[item] not in (MISSING, WORN):
                    continue
                verdict = "fail" if item in fail else "pass" if item in ok else "none"
                scores[item].add(gt[item], verdict)
        if n % 250 == 0:
            print(f"  {n}/{len(images)} images, {time.time() - t0:.0f} s")

    print(f"\n{args.split} split: {stats['images']} images, {stats['people']} people found "
          f"({stats['people_with_pose']} with pose), {stats['images_without_people']} images with no person")
    print(f"labelled hairnet/glove boxes: {stats['labelled_boxes']}, of which {stats['orphan_boxes']} "
          f"belong to no detected person (unusable by a person-first pipeline)")
    print(f"\nper person, one check, model {Path(args.model).name} at conf {args.conf}, "
          f"hairnet absence {'counts' if args.absence else 'does not count'}, "
          f"{'every image' if args.with_copies else 'one copy per picture'}")
    print(f"{'item':<9}{'missing':>8}{'worn':>7}{'catch':>8}{'false alarm':>13}{'precision':>11}{'decided':>9}")
    for item in ITEMS:
        r = scores[item].row()
        print(f"{item:<9}{r['missing']:>8}{r['worn']:>7}{r['catch']:>8.1%}{r['false_alarm']:>13.1%}"
              f"{r['precision']:>11.1%}{r['decided']:>9.1%}")
    print(f"\n{time.time() - t0:.0f} s")


if __name__ == "__main__":
    main()
