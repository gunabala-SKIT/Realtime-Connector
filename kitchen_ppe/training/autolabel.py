"""Label recorded clips automatically from their known state (plan §5, step 2).

    python -m kitchen_ppe.training.autolabel --session 2026-12-09 --clip G=glove --clip B=no_glove
    python -m kitchen_ppe.training.autolabel --session 2026-12-09 --clip H1=glove:hairnet --clip H2=no_glove:hairnet
    python -m kitchen_ppe.training.autolabel --session 2026-12-09 --clip G --clip B --heads-only

Each clip was recorded in one state (record.py), so the label of every hand and head in it is
known: `CLIP=hand_class[:head_class]` (the head class defaults to --head, no_hairnet). Only where
the hands and head are is needed. COCO person detector -> pose -> body parts finds them:

- Hands: regions.py's hand box (wrist pushed past the elbow line). If the PPE model has a
  glove/no_glove box on that hand (IoU >= 0.2, either class), its tighter box is used instead.
- Head: a hairnet sits on the hair, so the box must cover the whole head from every side. The
  app's face-based head box shrinks onto the face when the person turns, so the label box is built
  from what does not turn: its top is the person box's top, its size 0.75 x the drop from there to
  the shoulder line (crown to shoulders is about 1.3 head heights), centred on the ears (else the
  face, else the shoulders). No head label when the top is not the head: the person box touches
  the frame top, the head is cut off at a side edge, a wrist is raised above the head line, or the person is bent over (face below the
  head box). If the PPE model has a hairnet/no_hairnet box on it (IoU >= 0.3), that box is used.

Someone else walking through a clip is not in the clip's state. --one-person skips frames with more
than one person; --skip-contrary skips frames where the PPE model sees the opposite head class
anywhere (no_hairnet in a hairnet clip, and back) at conf >= 0.4. Neither catches everyone: the
review still has to drop the rest.

--heads-only re-does the heads of an already labelled clip and keeps its frames and hand boxes as
they are (so a finished review of the hands stays valid; heads go after the hands, so the
reviewed box numbers do not move).

Frames with nobody, and frames where the person hardly moved since the last kept one (64-bit hash
of the person crop within --same-bits), are skipped. Writes, for the review page and training:

    kitchen_ppe/training/site/labelled/<session>/<clip>/images/<name>.jpg   (1280 px wide)
    kitchen_ppe/training/site/labelled/<session>/<clip>/labels/<name>.txt   (YOLO rows)
    kitchen_ppe/training/site/labelled/<session>/<clip>/boxes.json           (pixel boxes per frame)
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import cv2
import yaml

from kitchen_ppe.backend.ppe.models import UltralyticsPose, UltralyticsPPE
from kitchen_ppe.backend.ppe.regions import (FACE, L_EAR, L_SHOULDER, L_WRIST, R_EAR, R_SHOULDER, R_WRIST, Box,
                                              Pose, _kp, hands, iou, match_poses)
from kitchen_ppe.training.prepare_dataset import OUT as PUBLIC, dhash, hamming

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
SITE = HERE / "site"
WIDTH = 1280
HAND_CLASSES = {"glove", "no_glove"}
HEAD_CLASSES = {"hairnet", "no_hairnet"}
HEAD_PER_DROP = 0.75   # head side / (person top -> shoulder line)
MIN_HEAD_PX = 20


def class_names() -> list[str]:
    names = yaml.safe_load((PUBLIC / "kitchen-ppe.yaml").read_text(encoding="utf-8"))["names"]
    return [names[k] for k in sorted(names)]


def snap(box, dets, classes: set[str], min_iou: float):
    """The model's box of one of `classes` that best overlaps `box`, else `box` itself."""
    best = max((d for d in dets if d.cls in classes), key=lambda d: iou(box, d.box), default=None)
    return best.box if best is not None and iou(box, best.box) >= min_iou else box


def full_head(person: Box, pose: Pose, min_conf: float, frame_w: float = 1e9) -> Box | None:
    """Whole-head box (hair included) from the person box top and the shoulder line; None when the
    top of the person box is probably not the top of the head."""
    top = person[1]
    if top <= 2:
        return None
    shoulders = [p for p in (_kp(pose, L_SHOULDER, min_conf), _kp(pose, R_SHOULDER, min_conf)) if p]
    if not shoulders:
        return None
    sy = sum(p[1] for p in shoulders) / len(shoulders)
    side = HEAD_PER_DROP * (sy - top)
    if side < MIN_HEAD_PX:
        return None
    for wi in (L_WRIST, R_WRIST):
        w = _kp(pose, wi, min_conf)
        if w is not None and w[1] < top + side:
            return None
    ears = [p for p in (_kp(pose, L_EAR, min_conf), _kp(pose, R_EAR, min_conf)) if p]
    face = [p for p in (_kp(pose, i, min_conf) for i in FACE) if p]
    anchor = ears or face or shoulders
    cx = sum(p[0] for p in anchor) / len(anchor)
    box = (cx - side / 2, top - 0.03 * side, cx + side / 2, top + 0.97 * side)
    if face and sum(p[1] for p in face) / len(face) > box[3]:
        return None
    if min(box[2], frame_w) - max(box[0], 0.0) < 0.75 * side:   # cut off at a side edge
        return None
    return box


def yolo_row(cls: int, box, w: int, h: int) -> str | None:
    x1, y1, x2, y2 = max(0.0, box[0]), max(0.0, box[1]), min(float(w), box[2]), min(float(h), box[3])
    if x2 - x1 < 4 or y2 - y1 < 4:
        return None
    return f"{cls} {(x1 + x2) / 2 / w:.6f} {(y1 + y2) / 2 / h:.6f} {(x2 - x1) / w:.6f} {(y2 - y1) / h:.6f}"


def rounded(box) -> list[float]:
    return [round(v, 1) for v in box]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", required=True)
    ap.add_argument("--clip", action="append", required=True,
                    help="CLIP=hand_class[:head_class], e.g. G=glove, H1=glove:hairnet; with --heads-only CLIP[=...]")
    ap.add_argument("--head", default="no_hairnet", help="head class when a clip names none, or 'none'")
    ap.add_argument("--heads-only", action="store_true", help="re-do the heads of labelled clips, keep their hands")
    ap.add_argument("--one-person", action="store_true", help="skip frames with more than one person")
    ap.add_argument("--skip-contrary", action="store_true", help="skip frames where the model sees the opposite head class")
    ap.add_argument("--model", default=str(REPO / "kitchen_ppe" / "models" / "ppe_site.pt"))
    ap.add_argument("--person-conf", type=float, default=0.4)
    ap.add_argument("--kp-conf", type=float, default=0.5)
    ap.add_argument("--same-bits", type=int, default=4)
    ap.add_argument("--device", default=None)
    args = ap.parse_args()

    from ultralytics import YOLO

    names = class_names()
    persons = YOLO(str(REPO / "yolo11n.pt"))
    pose = UltralyticsPose(str(REPO / "yolo11n-pose.pt"), args.device, 0.4, 640)
    ppe = UltralyticsPPE(args.model, args.device, 0.15, 640)

    def people_and_poses(img):
        r = persons.predict(img, classes=[0], conf=args.person_conf, device=args.device, verbose=False)[0]
        people = [tuple(map(float, b)) for b in r.boxes.xyxy.tolist()] if r.boxes is not None else []
        return people, (match_poses(people, pose.estimate(img)) if people else [])

    def heads(img, people, poses, dets, head_cls) -> list[dict]:
        out = []
        if head_cls is None:
            return out
        for person, ps in zip(people, poses):
            box = full_head(person, ps, args.kp_conf, img.shape[1]) if ps is not None else None
            if box is not None:
                out.append({"cls": head_cls, "box": rounded(snap(box, dets, HEAD_CLASSES, 0.3)), "part": "head"})
        return out

    for spec in args.clip:
        clip, _, labels = spec.partition("=")
        hand_name, _, head_name = labels.partition(":")
        head_name = head_name or args.head
        head_cls = None if head_name == "none" else names.index(head_name)
        out = SITE / "labelled" / args.session / clip
        stats = {"kept": 0, "hands": 0, "heads": 0}

        if args.heads_only:
            meta = json.loads((out / "boxes.json").read_text(encoding="utf-8"))
            for name, boxes in meta["frames"].items():
                img = cv2.imread(str(out / "images" / name))
                h, w = img.shape[:2]
                people, poses = people_and_poses(img)
                kept = [b for b in boxes if b["part"] != "head"]
                kept += heads(img, people, poses, ppe.detect(img), head_cls)
                meta["frames"][name] = kept
                rows = [r for r in (yolo_row(b["cls"], b["box"], w, h) for b in kept) if r]
                (out / "labels" / f"{Path(name).stem}.txt").write_text("\n".join(rows) + "\n", encoding="utf-8")
                stats["kept"] += 1
                stats["hands"] += sum(b["part"] == "hand" for b in kept)
                stats["heads"] += sum(b["part"] == "head" for b in kept)
            (out / "boxes.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
            print(f"clip {clip} heads re-done ({head_name}): {stats}")
            continue

        hand_cls = names.index(hand_name)
        src = SITE / "raw" / args.session / clip
        (out / "images").mkdir(parents=True, exist_ok=True)
        (out / "labels").mkdir(parents=True, exist_ok=True)
        frames = sorted(src.glob("*.jpg"))
        meta_frames: dict[str, list[dict]] = {}
        stats.update(frames=len(frames), nobody=0, still=0, others=0)
        contrary = None
        if head_cls is not None:
            contrary = head_name[3:] if head_name.startswith("no_") else "no_" + head_name
        last_hash = None
        for f in frames:
            img = cv2.imread(str(f))
            if img is None:
                continue
            h0, w0 = img.shape[:2]
            img = cv2.resize(img, (WIDTH, round(h0 * WIDTH / w0)), interpolation=cv2.INTER_AREA)
            h, w = img.shape[:2]
            people, poses = people_and_poses(img)
            if not people:
                stats["nobody"] += 1
                continue
            x1, y1 = int(min(p[0] for p in people)), int(min(p[1] for p in people))
            x2, y2 = int(max(p[2] for p in people)), int(max(p[3] for p in people))
            hsh = dhash(cv2.cvtColor(img[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY))
            if last_hash is not None and hamming(hsh, last_hash) <= args.same_bits:
                stats["still"] += 1
                continue
            dets = ppe.detect(img)
            if (args.one_person and len(people) > 1) or                     (args.skip_contrary and any(d.cls == contrary and d.conf >= 0.4 for d in dets)):
                stats["others"] += 1
                continue
            boxes: list[dict] = []
            for ps in poses:
                if ps is None:
                    continue
                for hand in hands(ps, args.kp_conf):
                    boxes.append({"cls": hand_cls, "box": rounded(snap(hand.box, dets, HAND_CLASSES, 0.2)), "part": "hand"})
            boxes += heads(img, people, poses, dets, head_cls)
            rows = [r for r in (yolo_row(b["cls"], b["box"], w, h) for b in boxes) if r]
            if not rows:
                stats["nobody"] += 1
                continue
            last_hash = hsh
            cv2.imwrite(str(out / "images" / f.name), img, [cv2.IMWRITE_JPEG_QUALITY, 92])
            (out / "labels" / f"{f.stem}.txt").write_text("\n".join(rows) + "\n", encoding="utf-8")
            meta_frames[f.name] = boxes
            stats["kept"] += 1
            stats["hands"] += sum(b["part"] == "hand" for b in boxes)
            stats["heads"] += sum(b["part"] == "head" for b in boxes)
        (out / "boxes.json").write_text(json.dumps({"names": names, "frames": meta_frames}, indent=1), encoding="utf-8")
        print(f"clip {clip} ({hand_name}, head {head_name}): {stats}")


if __name__ == "__main__":
    main()
