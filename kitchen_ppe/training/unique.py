"""One copy per picture, for scoring (plan §5, step 1).

    python -m kitchen_ppe.training.unique                                    # counts only
    python -m kitchen_ppe.training.unique --model kitchen_ppe/models/ppe.pt  # + box scores on it

prepare_dataset keeps every frame of a camera scene, and the dataset's own Roboflow export holds
2-6 augmented copies of most frames (rotated, flipped, sheared, noise). So a scene's copies sit in
the same split. That's no leak, but a test score counts those pictures 2-6 times, rotated people
included. Here, going through the split in file order, an image is left out when it is a direct
copy of one already kept:

* byte-identical, or
* the same Roboflow source name (the part before `.rf.`) and within 12 bits in some rotation/flip
  (prepare_dataset's same-name rule; augmented copies of a video frame share its name), or
* within 3 bits in some rotation/flip, unless either is a video frame - on a fixed camera,
  different moments are that close - or either hash has little detail (plain white backgrounds
  make different photos look alike).

Direct copies only, never chains: prepare_dataset's union-find linking is right for keeping a
subject in one split, but chained through look-alike pictures it would drop distinct photos here.

Writes datasets/kitchen-hygiene-gear/{split}-unique.txt and kitchen-ppe-{split}-unique.yaml, so
Ultralytics can score the list; evaluate.py uses the same list by default.
"""
from __future__ import annotations

import argparse
import collections
import csv
import hashlib
from pathlib import Path

import cv2
import yaml

from kitchen_ppe.training.prepare_dataset import (NEAR_DUP_BITS, OUT, SAME_NAME_BITS, dhash8, distance,
                                                  source_name, video_of)

MIN_DETAIL_BITS = 12   # a dhash with fewer set (or unset) bits than this is mostly flat image


def detailed(h: int) -> bool:
    ones = h.bit_count()
    return MIN_DETAIL_BITS <= ones <= 64 - MIN_DETAIL_BITS


def keep_one_per_picture(md5s: list[str], hashes: list[list[int]], names: list[str]) -> list[int]:
    """Indices to keep, in order. `hashes[i]` is dhash8 of image i, `names[i]` its original name."""
    kept: list[int] = []
    by_md5: set[str] = set()
    by_name: dict[str, list[int]] = collections.defaultdict(list)
    bands: list[dict[int, list[int]]] = [collections.defaultdict(list) for _ in range(4)]
    for i, (m, h8, name) in enumerate(zip(md5s, hashes, names)):
        if m in by_md5:
            continue
        sname = source_name(name)
        if any(distance(h8, hashes[k]) <= SAME_NAME_BITS for k in by_name[sname]):
            continue
        if video_of(name) is None and detailed(h8[0]):
            # candidates share a 16-bit band with one of this image's orientations (exact within 3 bits)
            cand = {k for h in h8 for b in range(4) for k in bands[b].get((h >> (16 * b)) & 0xFFFF, ())}
            if any(distance(h8, hashes[k]) <= NEAR_DUP_BITS for k in cand):
                continue
        kept.append(i)
        by_md5.add(m)
        by_name[sname].append(i)
        if video_of(name) is None and detailed(h8[0]):
            for b in range(4):
                bands[b][(h8[0] >> (16 * b)) & 0xFFFF].append(i)
    return kept


def unique_images(split: str = "test", data: Path = OUT) -> tuple[list[Path], int]:
    """(kept image paths in file order, number of images in the split)."""
    rows = sorted((r for r in csv.DictReader((data / "manifest.csv").open(encoding="utf-8")) if r["split"] == split),
                  key=lambda r: r["file"])
    paths = {p.stem: p for p in (data / split / "images").iterdir()}
    imgs = [paths[r["file"]] for r in rows]
    md5s, hashes = [], []
    for p in imgs:
        md5s.append(hashlib.md5(p.read_bytes()).hexdigest())
        gray = cv2.imread(str(p), cv2.IMREAD_GRAYSCALE)
        if gray is None:
            raise SystemExit(f"cannot read {p}")
        hashes.append(dhash8(gray))
    keep = keep_one_per_picture(md5s, hashes, [r["original"] for r in rows])
    return [imgs[i] for i in keep], len(imgs)


def write_list(split: str = "test", data: Path = OUT) -> tuple[Path, list[Path], int]:
    """Writes the list and a dataset yaml that points val/test at it; returns (yaml, kept, total)."""
    kept, total = unique_images(split, data)
    lst = data / f"{split}-unique.txt"
    lst.write_text("".join(f"{p.resolve()}\n" for p in kept), encoding="utf-8")
    names = yaml.safe_load((data / "kitchen-ppe.yaml").read_text(encoding="utf-8"))["names"]
    cfg = data / f"kitchen-ppe-{split}-unique.yaml"
    cfg.write_text(yaml.safe_dump({"path": str(data.resolve()), "train": "train/images", "val": lst.name,
                                   "test": lst.name, "names": names}, sort_keys=False), encoding="utf-8")
    return cfg, kept, total


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", default="test")
    ap.add_argument("--model", help="also score this model's boxes on the one-copy list")
    ap.add_argument("--batch", type=int, default=16)
    ap.add_argument("--workers", type=int, default=2)
    args = ap.parse_args()
    cfg, kept, total = write_list(args.split)
    print(f"{args.split}: {total} images, {len(kept)} after keeping one copy per picture "
          f"({total - len(kept)} copies left out) -> {cfg.name}")
    if args.model:
        from ultralytics import YOLO

        from kitchen_ppe.training.train import RUNS, print_scores
        m = YOLO(args.model).val(data=str(cfg), split="test", imgsz=640, batch=args.batch, workers=args.workers,
                                 project=str(RUNS), name=f"{Path(args.model).stem}-{args.split}-unique",
                                 exist_ok=True, plots=False)
        print_scores(m, f"{args.split.upper()} SPLIT, one copy per picture")


if __name__ == "__main__":  # required on Windows: dataloader workers re-import this module
    main()
