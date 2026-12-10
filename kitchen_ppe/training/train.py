"""Train the kitchen PPE detector on the cleaned Kitchen Hygiene Gear set, then score it on the
held-out test split (plan §5, step 2).

    python -m kitchen_ppe.training.prepare_dataset          # once: builds the dataset + yaml
    python -m kitchen_ppe.training.train --pilot             # 36% of train (~6k images), 10 epochs -> models/ppe_pilot.pt
    python -m kitchen_ppe.training.train                     # full set, 60 epochs  -> models/ppe.pt

The monitor loads kitchen_ppe/models/ppe.pt by default; a pilot model is tried with
KPPE_PPE_MODEL=kitchen_ppe/models/ppe_pilot.pt in configs/.env.

Defaults are for the GTX 1660 (6 GB), from phase14_ppe/train.py's measurements: YOLO11n (yolo11s
at batch 16 spills out of GPU memory), batch 16, 2 dataloader workers (4 never start on Windows),
amp=False (16-series cards give NaNs under AMP). The full run is ~16.7k images x 60 epochs: ~29 h
on the 1660 (measured), a few hours on a cloud GPU. --resume continues it from the last saved epoch.

Ultralytics is AGPL-3.0; see the plan's licensing note before shipping a trained model commercially.
"""
from __future__ import annotations

import argparse
import shutil
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
DATA_YAML = HERE / "datasets" / "kitchen-hygiene-gear" / "kitchen-ppe.yaml"
MODELS = HERE.parent / "models"
RUNS = HERE / "runs"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pilot", action="store_true", help="quick run: 36%% of train (~6k images), 10 epochs (~2.2 h on the 1660), saved as ppe_pilot.pt")
    ap.add_argument("--model", default=str(REPO / "yolo11n.pt"), help="COCO-pretrained starting weights")
    ap.add_argument("--epochs", type=int)
    ap.add_argument("--fraction", type=float, help="share of the train split to use")
    ap.add_argument("--imgsz", type=int, default=640)
    ap.add_argument("--batch", type=int, default=16)
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--out", type=Path, help="where the best checkpoint is copied")
    ap.add_argument("--resume", action="store_true",
                    help="continue an interrupted run from its last saved epoch (runs/<train|pilot>/weights/last.pt)")
    args = ap.parse_args()
    epochs = args.epochs or (10 if args.pilot else 60)
    fraction = args.fraction or (0.36 if args.pilot else 1.0)
    out = args.out or MODELS / ("ppe_pilot.pt" if args.pilot else "ppe.pt")
    name = "pilot" if args.pilot else "train"
    if not DATA_YAML.exists():
        raise SystemExit(f"{DATA_YAML} not found - run python -m kitchen_ppe.training.prepare_dataset first")

    from ultralytics import YOLO

    if args.resume:
        last = RUNS / name / "weights" / "last.pt"
        if not last.exists():
            raise SystemExit(f"{last} not found - nothing to resume")
        model = YOLO(str(last))
        model.train(resume=True)   # every other setting comes from the interrupted run
    else:
        model = YOLO(args.model)
        model.train(
            data=str(DATA_YAML), epochs=epochs, fraction=fraction, imgsz=args.imgsz, batch=args.batch,
            workers=args.workers, patience=10, amp=False, seed=0, deterministic=False, plots=True,
            close_mosaic=min(10, max(1, epochs // 3)),   # default 10 would switch mosaic off for a whole short run
            project=str(RUNS), name=name, exist_ok=True,
        )
    best = Path(model.trainer.best)
    out.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(best, out)
    print(f"\nbest checkpoint -> {out}")

    # Held-out test split: cleaned of duplicates, so nothing in it has a twin in train.
    metrics = YOLO(str(out)).val(data=str(DATA_YAML), split="test", imgsz=args.imgsz, batch=args.batch,
                                 workers=args.workers, project=str(RUNS), name=f"{name}-test", exist_ok=True,
                                 plots=True)
    print_scores(metrics, "TEST SPLIT (held out, with copies; see unique.py)")


def print_scores(metrics, title: str) -> None:
    names = metrics.names
    print(f"\n{title}\n{'':<22} precision  recall  mAP50  mAP50-95")
    for i, c in enumerate(metrics.box.ap_class_index):
        p, r, ap50, ap = metrics.box.class_result(i)
        print(f"  {names[int(c)]:<20} {p:9.3f} {r:7.3f} {ap50:6.3f} {ap:8.3f}")
    print(f"  {'all':<20} {metrics.box.mp:9.3f} {metrics.box.mr:7.3f} {metrics.box.map50:6.3f} {metrics.box.map:8.3f}")


if __name__ == "__main__":  # required on Windows: dataloader workers re-import this module
    main()
