"""Turn the downloaded Kitchen Hygiene Gear zip into a clean YOLO dataset (plan §5, step 1).

    python -m kitchen_ppe.training.prepare_dataset

Reads   kitchen_ppe/training/datasets/raw/kitchen_hygiene_gear.zip   (Zenodo 10.5281/zenodo.16329852,
        CC BY 4.0, MD5 04e7eed90b175251a494766c34104b57 - checked here before anything else)
Writes  kitchen_ppe/training/datasets/kitchen-hygiene-gear/{train,valid,test}/{images,labels}
        kitchen_ppe/training/datasets/kitchen-hygiene-gear/manifest.csv   (short file name -> original name)
        kitchen_ppe/training/datasets/kitchen-hygiene-gear/kitchen-ppe.yaml   (absolute path inside)

What it fixes, measured on the download (2026-12-07). The published splits leak: the same photo,
and frames of the same camera, sit in both train and test, which inflates test scores. Checked by
eye on contact sheets of matching pairs and of the largest groups.

Images are linked when they are byte-identical, or their 64-bit difference hashes are within 3 bits
in any of the 8 rotations/flips, or they share a Roboflow source name (the part before `.rf.`) and
are within 12 bits, or they are frames of the same video (`glove01_mp4-25`, `Frame_12_802_108`).
12 is the valley between the two peaks of the same-name distance histogram: 0-10 bits is the same
photo augmented, ~26 bits a different photo that happens to have the same generic name (`100_jpg`).
Every linked group is one subject, and goes whole into one split:

* Photo groups (up to 12 images, no video frame): one photo, re-uploaded under several names and
  exported by Roboflow with 2-6 augmented copies each (rotated 90/180 degrees, flipped, sheared,
  noise, cutout squares), the copies spread over all three splits. One copy is kept: test before
  valid before train, so the published test split loses as little as possible. (Ultralytics does
  its own flips and colour changes while training; upside-down people don't occur on a camera.)
* Scenes (video frames, or more than 12 images): one fixed CCTV camera - frames of its videos,
  linked across videos because the static room dominates the hash. All frames are kept (they are
  different moments) and the whole scene goes to one split, balanced largest-first towards
  80 / 10 / 10 % of scene images for train / valid / test.
* A few label rows are polygons, not boxes - converted to their bounding box.
* macOS `__MACOSX/` resource-fork entries in the archive - skipped.
* Coordinates are clipped to 0-1; rows with no area or an unknown class are dropped (and counted).

All 7 classes are kept (glove, hairnet, incorrect_mask, mask, no_glove, no_hairnet, no_mask). The
PPE checks use the four hairnet/glove ones and ignore the masks, which are ready for when masks
come on the roadmap.

Images were stretched to 640x640 by the dataset's own export. That's left as is (there's no
original to restore); it's one more reason the model must be fine-tuned on real kitchen footage (P3).
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import re
import shutil
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np
import yaml

HERE = Path(__file__).resolve().parent
RAW_ZIP = HERE / "datasets" / "raw" / "kitchen_hygiene_gear.zip"
OUT = HERE / "datasets" / "kitchen-hygiene-gear"
EXPECTED_MD5 = "04e7eed90b175251a494766c34104b57"
ROOT = "kitchen hygiene gear/"
SPLITS = ("train", "valid", "test")
NAMES = ["glove", "hairnet", "incorrect_mask", "mask", "no_glove", "no_hairnet", "no_mask"]
SPLIT_PRIORITY = {"test": 0, "valid": 1, "train": 2}   # which copy of a duplicate group survives
NEAR_DUP_BITS = 3      # any two images this close (in some rotation/flip) are copies; the LSH bands guarantee <= 3
SAME_NAME_BITS = 12    # images with the same Roboflow source name: copies up to this distance (see the docstring)
SCENE_MIN = 13         # a linked group this big, or with any video frame, is a camera scene, kept whole
SCENE_SHARE = {"train": 0.8, "valid": 0.1, "test": 0.1}
VIDEO_PATTERNS = (re.compile(r"^(.+?)_(?:mp4|avi|mov|mkv)-\d+", re.I),      # glove01_mp4-25
                  re.compile(r"^(Frame_.+)_\d+_(?:jpe?g|png)$", re.I))      # Frame_12_802_108_jpg


# ------------------------------------------------------------------ labels
def parse_label_line(line: str, n_classes: int = len(NAMES)) -> tuple[int, float, float, float, float] | None:
    """One YOLO label row -> (cls, cx, cy, w, h), or None if unusable. Box rows have 5 tokens;
    polygon rows (cls x1 y1 x2 y2 ...) become their bounding box."""
    parts = line.split()
    if len(parts) < 5:
        return None
    try:
        cls = int(parts[0])
        vals = [float(v) for v in parts[1:]]
    except ValueError:
        return None
    if not 0 <= cls < n_classes:
        return None
    if len(vals) == 4:
        cx, cy, w, h = vals
        x1, y1, x2, y2 = cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2
    elif len(vals) >= 6 and len(vals) % 2 == 0:
        xs, ys = vals[0::2], vals[1::2]
        x1, y1, x2, y2 = min(xs), min(ys), max(xs), max(ys)
    else:
        return None
    x1, y1, x2, y2 = (min(1.0, max(0.0, v)) for v in (x1, y1, x2, y2))
    if x2 - x1 <= 1e-4 or y2 - y1 <= 1e-4:
        return None
    return cls, (x1 + x2) / 2, (y1 + y2) / 2, x2 - x1, y2 - y1


def format_row(row: tuple[int, float, float, float, float]) -> str:
    return f"{row[0]} " + " ".join(f"{v:.6f}" for v in row[1:])


# ----------------------------------------------------------- duplicates
def dhash(gray: np.ndarray) -> int:
    """64-bit difference hash: is each pixel brighter than its right neighbour, on a 9x8 thumbnail.
    Survives re-encoding, small resizes and brightness changes; different photos almost never match."""
    small = cv2.resize(gray, (9, 8), interpolation=cv2.INTER_AREA)
    bits = (small[:, 1:] > small[:, :-1]).flatten()
    return int("".join("1" if b else "0" for b in bits), 2)


def dhash8(gray: np.ndarray) -> list[int]:
    """dhash of the image in all 8 rotations/flips; [0] is the image as it is."""
    out = []
    for k in range(4):
        r = np.rot90(gray, k)
        out += [dhash(np.ascontiguousarray(r)), dhash(np.ascontiguousarray(r[:, ::-1]))]
    return out


def hamming(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def distance(h8_a: list[int], h8_b: list[int]) -> int:
    """Bits between two images, allowing either to be rotated/flipped."""
    return min(hamming(v, h8_b[0]) for v in h8_a)


def source_name(fname: str) -> str:
    """Roboflow export name -> the uploaded file's name: 'x_jpg.rf.<hash>.jpg' -> 'x_jpg'."""
    return re.split(r"\.rf\.", fname)[0]


def video_of(fname: str) -> str | None:
    src = source_name(fname)
    for pat in VIDEO_PATTERNS:
        m = pat.match(src)
        if m:
            return m.group(1)
    return None


def assign_scenes(sizes: list[int], keys: list[str], share: dict[str, float] = SCENE_SHARE) -> list[str]:
    """Whole scenes to splits, deterministically: largest first (ties by MD5 of the key), each to
    the split furthest below its target share of the scene images handed out so far."""
    order = sorted(range(len(sizes)), key=lambda i: (-sizes[i], hashlib.md5(keys[i].encode("utf-8")).hexdigest()))
    given = {s: 0 for s in share}
    out = [""] * len(sizes)
    for i in order:
        total = sum(given.values()) + sizes[i]
        s = max(share, key=lambda sp: (share[sp] * total - given[sp], share[sp]))
        out[i] = s
        given[s] += sizes[i]
    return out


class _UnionFind:
    def __init__(self, n: int) -> None:
        self.p = list(range(n))

    def find(self, i: int) -> int:
        while self.p[i] != i:
            self.p[i] = self.p[self.p[i]]
            i = self.p[i]
        return i

    def union(self, a: int, b: int) -> None:
        self.p[self.find(a)] = self.find(b)


def linked_groups(md5s: list[str], hashes: list[list[int]], names: list[str],
                  max_bits: int = NEAR_DUP_BITS, same_name_bits: int = SAME_NAME_BITS) -> list[list[int]]:
    """Groups (index lists, size >= 2) of linked images - see the module docstring. `hashes[i]` is
    dhash8 of image i, `names[i]` its file name.

    Near-copy candidates come from 4 bands of 16 bits over all 8 orientations: two hashes within 3
    bits of each other always share at least one band exactly, so no pair is missed without
    comparing all 31k x 31k."""
    n = len(md5s)
    videos = [video_of(x) for x in names]
    same_video = lambda i, j: videos[i] is not None and videos[i] == videos[j]
    uf = _UnionFind(n)
    by_md5: dict[str, int] = {}
    for i, m in enumerate(md5s):
        if m in by_md5:
            uf.union(i, by_md5[m])
        else:
            by_md5[m] = i
    first_frame: dict[str, int] = {}
    for i, v in enumerate(videos):
        if v is not None:
            uf.union(i, first_frame.setdefault(v, i))
    seen: set[tuple[int, int]] = set()
    for band in range(4):
        buckets: dict[int, set[int]] = collections.defaultdict(set)
        for i, h8 in enumerate(hashes):
            for h in h8:
                buckets[(h >> (16 * band)) & 0xFFFF].add(i)
        for members in buckets.values():
            if len(members) < 2 or len(members) > 1000:   # a huge bucket is a flat/blank-image band, not evidence
                continue
            ms = sorted(members)
            for a in range(len(ms)):
                for b in range(a + 1, len(ms)):
                    i, j = ms[a], ms[b]
                    if (i, j) in seen or same_video(i, j):
                        continue
                    seen.add((i, j))
                    if distance(hashes[i], hashes[j]) <= max_bits:
                        uf.union(i, j)
    by_name: dict[str, list[int]] = collections.defaultdict(list)
    for i, x in enumerate(names):
        if videos[i] is None:
            by_name[source_name(x)].append(i)
    for members in by_name.values():
        for a in range(len(members)):
            for b in range(a + 1, len(members)):
                i, j = members[a], members[b]
                if distance(hashes[i], hashes[j]) <= same_name_bits:
                    uf.union(i, j)
    groups: dict[int, list[int]] = collections.defaultdict(list)
    for i in range(n):
        groups[uf.find(i)].append(i)
    return [g for g in groups.values() if len(g) > 1]


def keeper(group: list[int], splits: list[str], names: list[str]) -> int:
    """The one image of a duplicate group to keep: test before valid before train, then by name."""
    return min(group, key=lambda i: (SPLIT_PRIORITY[splits[i]], names[i]))


# ---------------------------------------------------------------- main
@dataclass
class Report:
    images_in: dict[str, int] = field(default_factory=dict)
    images_out: dict[str, int] = field(default_factory=dict)
    exact_groups: int = 0
    photo_groups: int = 0
    cross_split_groups: int = 0                                   # photo groups spread over >1 published split
    dropped: collections.Counter = field(default_factory=collections.Counter)  # published split -> copies removed
    scenes: collections.Counter = field(default_factory=collections.Counter)   # split -> whole scenes given to it
    scene_images: collections.Counter = field(default_factory=collections.Counter)
    moved: int = 0                                                # kept images now in another split than published
    polygons: int = 0
    bad_rows: int = 0
    boxes: dict[str, collections.Counter] = field(default_factory=dict)


def md5_of(path: Path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def prepare(zip_path: Path = RAW_ZIP, out: Path = OUT, check_md5: bool = True) -> Report:
    if check_md5:
        got = md5_of(zip_path)
        if got != EXPECTED_MD5:
            raise SystemExit(f"{zip_path} MD5 is {got}, expected {EXPECTED_MD5} - re-download it")
    z = zipfile.ZipFile(zip_path)
    entries = [n for n in z.namelist() if n.startswith(ROOT) and "/images/" in n and n.lower().endswith((".jpg", ".jpeg", ".png"))]
    entries.sort()
    rep = Report()
    splits = [n[len(ROOT):].split("/")[0] for n in entries]
    for s in SPLITS:
        rep.images_in[s] = splits.count(s)

    print(f"hashing {len(entries)} images in 8 orientations (about 6 minutes) ...")
    md5s, hashes = [], []
    for n in entries:
        data = z.read(n)
        md5s.append(hashlib.md5(data).hexdigest())
        gray = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_GRAYSCALE)
        if gray is None:
            raise SystemExit(f"cannot decode {n}")
        hashes.append(dhash8(gray))
    fnames = [n.rsplit("/", 1)[1] for n in entries]

    print("linking copies and scenes ...")
    rep.exact_groups = sum(1 for c in collections.Counter(md5s).values() if c > 1)
    original = splits
    splits = list(original)
    drop: set[int] = set()
    scenes: list[list[int]] = []
    for g in linked_groups(md5s, hashes, fnames):
        if len(g) >= SCENE_MIN or any(video_of(fnames[i]) for i in g):
            scenes.append(g)
            continue
        rep.photo_groups += 1
        if len({original[i] for i in g}) > 1:
            rep.cross_split_groups += 1
        k = keeper(g, original, entries)
        for i in g:
            if i != k:
                drop.add(i)
                rep.dropped[original[i]] += 1
    for g, sp in zip(scenes, assign_scenes([len(g) for g in scenes], [min(entries[i] for i in g) for g in scenes])):
        rep.scenes[sp] += 1
        rep.scene_images[sp] += len(g)
        for i in g:
            splits[i] = sp
    rep.moved = sum(1 for i in range(len(entries)) if i not in drop and splits[i] != original[i])

    if out.exists():
        shutil.rmtree(out)
    for s in SPLITS:
        (out / s / "images").mkdir(parents=True)
        (out / s / "labels").mkdir(parents=True)
        rep.boxes[s] = collections.Counter()
    label_names = set(z.namelist())
    original_split = original
    manifest = ["file,split,published_split,original"]
    for i, n in enumerate(entries):
        if i in drop:
            continue
        s = splits[i]
        fname = fnames[i]
        stem = fname.rsplit(".", 1)[0]
        # Short names: the Roboflow ones run to ~150 characters, past Windows' 260-character path limit.
        new_stem = f"{i:05d}"
        (out / s / "images" / f"{new_stem}.{fname.rsplit('.', 1)[1].lower()}").write_bytes(z.read(n))
        manifest.append(f"{new_stem},{s},{original_split[i]},\"{fname}\"")
        lab = f"{ROOT}{original_split[i]}/labels/{stem}.txt"
        rows = []
        if lab in label_names:
            for line in z.read(lab).decode("utf-8", "replace").splitlines():
                if not line.strip():
                    continue
                if len(line.split()) > 5:
                    rep.polygons += 1
                row = parse_label_line(line)
                if row is None:
                    rep.bad_rows += 1
                    continue
                rows.append(row)
                rep.boxes[s][NAMES[row[0]]] += 1
        (out / s / "labels" / f"{new_stem}.txt").write_text("\n".join(format_row(r) for r in rows) + ("\n" if rows else ""),
                                                         encoding="utf-8")
        rep.images_out[s] = rep.images_out.get(s, 0) + 1

    (out / "manifest.csv").write_text("\n".join(manifest) + "\n", encoding="utf-8")
    cfg = {"path": str(out.resolve()), "train": "train/images", "val": "valid/images", "test": "test/images",
           "names": dict(enumerate(NAMES))}
    (out / "kitchen-ppe.yaml").write_text(
        "# Kitchen Hygiene Gear v5 (Alashrafi & Badawood, 2025), CC BY 4.0, doi:10.5281/zenodo.16329852\n"
        "# Cleaned by kitchen_ppe/training/prepare_dataset.py (copies removed, videos kept in one split, polygons -> boxes).\n"
        + yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")
    return rep


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--zip", type=Path, default=RAW_ZIP)
    ap.add_argument("--out", type=Path, default=OUT)
    ap.add_argument("--skip-md5", action="store_true")
    args = ap.parse_args()
    rep = prepare(args.zip, args.out, check_md5=not args.skip_md5)
    print(f"\nphoto groups: {rep.photo_groups} ({rep.cross_split_groups} spread over several splits), "
          f"{sum(rep.dropped.values())} extra copies removed; {rep.exact_groups} sets of byte-identical files")
    print(f"scenes kept whole: {sum(rep.scenes.values())} ({sum(rep.scene_images.values())} images); "
          f"{rep.moved} kept images changed split")
    print(f"label rows: {rep.polygons} polygons converted, {rep.bad_rows} unusable rows dropped")
    print(f"{'split':<7}{'in':>8}{'removed':>9}{'scenes':>8}{'out':>8}   boxes per class")
    for s in SPLITS:
        boxes = ", ".join(f"{c} {rep.boxes[s][c]}" for c in NAMES)
        print(f"{s:<7}{rep.images_in[s]:>8}{rep.dropped[s]:>9}{rep.scenes[s]:>8}{rep.images_out.get(s, 0):>8}   {boxes}")
    print(f"\ndataset -> {args.out}\nconfig  -> {args.out / 'kitchen-ppe.yaml'}")


if __name__ == "__main__":
    main()
