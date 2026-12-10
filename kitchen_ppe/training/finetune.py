"""Fine-tune the PPE detector on reviewed site footage plus public data (plan §5, step 2).

    python -m kitchen_ppe.training.finetune --session 2026-12-09 --build-only   # dataset + counts
    python -m kitchen_ppe.training.finetune --session 2026-12-09                # build, then train

Site frames come from autolabel.py, with review.py's decisions applied: dropped frames are left
out, removed boxes too. Two safe clean-ups follow, because a fast review can miss them: of two
boxes on one body part that overlap (IoU > 0.3), only the first stays; a box less than half inside
the picture goes.

Split. A --holdout session (recorded at another time of day) is the honest test and goes to val
whole. Without one, the last --val-share of each clip, by time, is val: later minutes of the same
recording - better than random frames, but still the same light and the same person, so its scores
flatter the model.

Train set: the site train frames repeated --repeat times (so a few hundred frames are not drowned),
plus --public random public train images (fewer than all 16.7k: an epoch stays ~10 min on the
1660, and they keep the model from forgetting other kitchens). Val: site val plus --public-val
random public valid images, so the best epoch is not picked on the site alone.

Starts from models/ppe.pt; saves the best checkpoint as models/ppe_site.pt (the app keeps using
ppe.pt until KPPE_PPE_MODEL points at the new one).
"""
from __future__ import annotations

import argparse
import json
import random
import shutil
from pathlib import Path

import yaml

from kitchen_ppe.backend.ppe.regions import iou
from kitchen_ppe.training.prepare_dataset import OUT as PUBLIC

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
SITE = HERE / "site"
DATASET = SITE / "dataset"
MODELS = HERE.parent / "models"
RUNS = HERE / "runs"


def clean_boxes(boxes: list[dict], removed: set[int], w: float, h: float) -> list[dict]:
    out: list[dict] = []
    for k, b in enumerate(boxes):
        if k in removed:
            continue
        x1, y1, x2, y2 = b["box"]
        area = max(0.0, x2 - x1) * max(0.0, y2 - y1)
        inside = max(0.0, min(x2, w) - max(x1, 0.0)) * max(0.0, min(y2, h) - max(y1, 0.0))
        if area <= 0 or inside / area < 0.5:
            continue
        if any(o["part"] == b["part"] and iou(o["box"], b["box"]) > 0.3 for o in out):
            continue
        out.append(b)
    return out


def yolo_rows(boxes: list[dict], w: float, h: float) -> list[str]:
    rows = []
    for b in boxes:
        x1, y1 = max(0.0, b["box"][0]), max(0.0, b["box"][1])
        x2, y2 = min(w, b["box"][2]), min(h, b["box"][3])
        rows.append(f"{b['cls']} {(x1 + x2) / 2 / w:.6f} {(y1 + y2) / 2 / h:.6f} {(x2 - x1) / w:.6f} {(y2 - y1) / h:.6f}")
    return rows


def site_frames(session: str) -> list[tuple[str, str, Path, list[dict], tuple[int, int]]]:
    """(clip, name, image path, cleaned boxes, (w, h)) for every kept frame of a session, in time order."""
    import cv2
    root = SITE / "labelled" / session
    review_path = root / "review.json"
    review = json.loads(review_path.read_text(encoding="utf-8")) if review_path.exists() else {}
    out = []
    for clip_dir in sorted(p for p in root.iterdir() if (p / "boxes.json").exists()):
        meta = json.loads((clip_dir / "boxes.json").read_text(encoding="utf-8"))
        for name in sorted(meta["frames"]):
            d = review.get(f"{clip_dir.name}/{name}", {"keep": True, "removed": []})
            if not d["keep"]:
                continue
            img = clip_dir / "images" / name
            h, w = cv2.imread(str(img)).shape[:2]
            boxes = clean_boxes(meta["frames"][name], set(d["removed"]), w, h)
            if boxes:
                out.append((clip_dir.name, name, img, boxes, (w, h)))
    return out


def build(sessions: list[str], holdout: str | None, val_share: float, repeat: int, n_public: int,
          n_public_val: int, seed: int = 0) -> Path:
    if DATASET.exists():
        shutil.rmtree(DATASET)
    for split in ("train", "val"):
        (DATASET / split / "images").mkdir(parents=True)
        (DATASET / split / "labels").mkdir(parents=True)
    counts = {"train": 0, "val": 0}
    boxes_by_split: dict[str, dict[int, int]] = {"train": {}, "val": {}}

    def put(split: str, tag: str, frame) -> None:
        clip, name, img, boxes, (w, h) = frame
        stem = f"{tag}_{clip}_{Path(name).stem}"
        shutil.copy2(img, DATASET / split / "images" / f"{stem}.jpg")
        (DATASET / split / "labels" / f"{stem}.txt").write_text("\n".join(yolo_rows(boxes, w, h)) + "\n", encoding="utf-8")
        counts[split] += 1
        for b in boxes:
            boxes_by_split[split][b["cls"]] = boxes_by_split[split].get(b["cls"], 0) + 1

    for s in sessions:
        frames = site_frames(s)
        if holdout:
            for f in frames:
                put("train", s, f)
            continue
        for clip in sorted({f[0] for f in frames}):
            fs = [f for f in frames if f[0] == clip]
            cut = int(len(fs) * (1 - val_share))
            for f in fs[:cut]:
                put("train", s, f)
            for f in fs[cut:]:
                put("val", s, f)
    if holdout:
        for f in site_frames(holdout):
            put("val", holdout, f)

    rng = random.Random(seed)
    site_train = sorted((DATASET / "train" / "images").iterdir())
    public_train = sorted((PUBLIC / "train" / "images").iterdir())
    public_val = sorted((PUBLIC / "valid" / "images").iterdir())
    train_list = [p.resolve() for p in site_train] * repeat + [p.resolve() for p in rng.sample(public_train, n_public)]
    val_list = [p.resolve() for p in sorted((DATASET / "val" / "images").iterdir())] + \
               [p.resolve() for p in rng.sample(public_val, n_public_val)]
    rng.shuffle(train_list)
    (DATASET / "train.txt").write_text("".join(f"{p}\n" for p in train_list), encoding="utf-8")
    (DATASET / "val.txt").write_text("".join(f"{p}\n" for p in val_list), encoding="utf-8")
    names = yaml.safe_load((PUBLIC / "kitchen-ppe.yaml").read_text(encoding="utf-8"))["names"]
    cfg = DATASET / "kitchen-ppe-site.yaml"
    cfg.write_text(yaml.safe_dump({"path": str(DATASET.resolve()), "train": "train.txt", "val": "val.txt",
                                   "names": names}, sort_keys=False), encoding="utf-8")
    # a plain yaml for scoring the site val frames alone (evaluate.py --data / Ultralytics val)
    (DATASET / "kitchen-ppe.yaml").write_text(yaml.safe_dump({"path": str(DATASET.resolve()), "train": "train/images",
                                                              "val": "val/images", "names": names}, sort_keys=False),
                                              encoding="utf-8")
    label = {i: names[i] for i in names}
    print(f"site frames: train {counts['train']} (x{repeat} in the list), val {counts['val']}"
          f"{' (held-out session ' + holdout + ')' if holdout else ' (last ' + str(int(val_share * 100)) + '% of each clip)'}")
    for split in ("train", "val"):
        print(f"  {split} boxes: " + ", ".join(f"{label[c]} {n}" for c, n in sorted(boxes_by_split[split].items())))
    print(f"train list {len(train_list)} images ({n_public} public), val list {len(val_list)} ({n_public_val} public)")
    return cfg


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", action="append", required=True, help="reviewed session(s) to train on")
    ap.add_argument("--holdout", help="a session recorded at another time, used only for val")
    ap.add_argument("--val-share", type=float, default=0.2)
    ap.add_argument("--repeat", type=int, default=3)
    ap.add_argument("--public", type=int, default=3000)
    ap.add_argument("--public-val", type=int, default=600)
    ap.add_argument("--epochs", type=int, default=20)
    ap.add_argument("--batch", type=int, default=16)
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--model", default=str(MODELS / "ppe.pt"))
    ap.add_argument("--out", type=Path, default=MODELS / "ppe_site.pt")
    ap.add_argument("--build-only", action="store_true")
    args = ap.parse_args()

    cfg = build(args.session, args.holdout, args.val_share, args.repeat, args.public, args.public_val)
    if args.build_only:
        return
    from ultralytics import YOLO
    model = YOLO(args.model)
    model.train(data=str(cfg), epochs=args.epochs, imgsz=640, batch=args.batch, workers=args.workers,
                patience=8, amp=False, seed=0, deterministic=False, plots=True, optimizer="AdamW", lr0=0.0005,
                warmup_epochs=1, close_mosaic=min(5, args.epochs // 3), project=str(RUNS), name="site",
                exist_ok=True)
    best = Path(model.trainer.best)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(best, args.out)
    print(f"\nbest checkpoint -> {args.out}")


if __name__ == "__main__":  # required on Windows: dataloader workers re-import this module
    main()
