"""Dataset prep helpers and a tiny end-to-end run on a synthetic zip."""
from __future__ import annotations

import tempfile
import unittest
import zipfile
from pathlib import Path

import cv2
import numpy as np
import yaml

from kitchen_ppe.training import prepare_dataset as prep


def _jpeg(seed: int, size: int = 64) -> bytes:
    rng = np.random.default_rng(seed)
    img = cv2.resize(rng.integers(0, 255, (8, 8, 3), dtype=np.uint8), (size, size), interpolation=cv2.INTER_LINEAR)
    return cv2.imencode(".jpg", img)[1].tobytes()


class LabelRows(unittest.TestCase):
    def test_box_row(self):
        cls, cx, cy, w, h = prep.parse_label_line("4 0.5 0.5 0.2 0.4")
        self.assertEqual(cls, 4)
        self.assertAlmostEqual(w, 0.2)
        self.assertAlmostEqual(h, 0.4)

    def test_polygon_becomes_its_bounding_box(self):
        cls, cx, cy, w, h = prep.parse_label_line("1 0.1 0.1 0.3 0.1 0.3 0.4 0.1 0.4")
        self.assertEqual(cls, 1)
        self.assertAlmostEqual(cx, 0.2)
        self.assertAlmostEqual(cy, 0.25)
        self.assertAlmostEqual(w, 0.2)
        self.assertAlmostEqual(h, 0.3)

    def test_box_is_clipped_to_the_image(self):
        _, cx, _, w, _ = prep.parse_label_line("0 0.95 0.5 0.2 0.2")
        self.assertAlmostEqual(cx + w / 2, 1.0)

    def test_unusable_rows(self):
        for line in ("9 0.5 0.5 0.2 0.2", "1 0.5 0.5 0 0.2", "x 0.5 0.5 0.2 0.2", "1 0.5 0.5", "1 0.1 0.1 0.2"):
            self.assertIsNone(prep.parse_label_line(line), line)

    def test_format_round_trip(self):
        row = prep.parse_label_line("2 0.25 0.75 0.1 0.2")
        self.assertEqual(prep.format_row(row), "2 0.250000 0.750000 0.100000 0.200000")


class Duplicates(unittest.TestCase):
    def test_hash_survives_reencoding_but_not_another_image(self):
        a = cv2.imdecode(np.frombuffer(_jpeg(1, 256), np.uint8), cv2.IMREAD_GRAYSCALE)
        a2 = cv2.imdecode(cv2.imencode(".jpg", cv2.resize(a, (200, 200)), [cv2.IMWRITE_JPEG_QUALITY, 60])[1],
                          cv2.IMREAD_GRAYSCALE)
        b = cv2.imdecode(np.frombuffer(_jpeg(2, 256), np.uint8), cv2.IMREAD_GRAYSCALE)
        self.assertLessEqual(prep.hamming(prep.dhash(a), prep.dhash(a2)), prep.NEAR_DUP_BITS)
        self.assertGreater(prep.hamming(prep.dhash(a), prep.dhash(b)), 10)

    @staticmethod
    def _h8(h: int) -> list[int]:
        return [h] + [h ^ (0xFFFF << 48)] * 7     # other orientations far away

    def test_groups_join_exact_and_near_copies(self):
        # 0 and 2 share an md5; 1 is 3 bits from 0; 3 is far from everything.
        hashes = [self._h8(h) for h in (0, 0b111, 5 << 40, (1 << 63) | 0xFFFF)]
        groups = prep.linked_groups(["a", "b", "a", "c"], hashes, ["p.jpg", "q.jpg", "r.jpg", "s.jpg"])
        self.assertEqual([sorted(g) for g in groups], [[0, 1, 2]])

    def test_four_bits_apart_is_not_a_copy_unless_same_source_name(self):
        hashes = [self._h8(0), self._h8(0b1111)]
        self.assertEqual(prep.linked_groups(["a", "b"], hashes, ["x_jpg.rf.1.jpg", "y_jpg.rf.2.jpg"]), [])
        self.assertEqual(prep.linked_groups(["a", "b"], hashes, ["x_jpg.rf.1.jpg", "x_jpg.rf.2.jpg"]), [[0, 1]])
        far = [self._h8(0), self._h8((1 << 20) - 1)]   # 20 bits: same generic name, different photo
        self.assertEqual(prep.linked_groups(["a", "b"], far, ["100_jpg.rf.1.jpg", "100_jpg.rf.2.jpg"]), [])

    def test_rotated_and_flipped_copies_are_found(self):
        g = cv2.imdecode(np.frombuffer(_jpeg(5, 256), np.uint8), cv2.IMREAD_GRAYSCALE)
        h = [prep.dhash8(g), prep.dhash8(np.ascontiguousarray(np.rot90(g, 1))),
             prep.dhash8(np.ascontiguousarray(g[:, ::-1]))]
        groups = prep.linked_groups(["a", "b", "c"], h, ["p.jpg", "q.jpg", "r.jpg"])
        self.assertEqual([sorted(x) for x in groups], [[0, 1, 2]])

    def test_frames_of_one_video_are_linked_whatever_they_look_like(self):
        hashes = [self._h8(0), self._h8((1 << 40) - 1)]
        names = ["glove01_mp4-25_jpg.rf.a.jpg", "glove01_mp4-26_jpg.rf.b.jpg"]
        self.assertEqual(prep.linked_groups(["a", "b"], hashes, names), [[0, 1]])

    def test_video_names(self):
        self.assertEqual(prep.video_of("glove01_mp4-25_jpg.rf.ef32.jpg"), "glove01")
        self.assertEqual(prep.video_of("Frame_12_802_108_jpg.rf.1.jpg"), "Frame_12_802")
        self.assertIsNone(prep.video_of("image2965_jpg.rf.04eb.jpg"))
        self.assertEqual(prep.source_name("image2965_jpg.rf.04eb.jpg"), "image2965_jpg")

    def test_scenes_are_balanced_largest_first(self):
        sizes = [900, 600, 500, 300, 200, 100, 100, 50]
        out = prep.assign_scenes(sizes, [f"s{i}" for i in range(len(sizes))])
        self.assertEqual(out[0], "train")
        share = {sp: sum(n for n, o in zip(sizes, out) if o == sp) / sum(sizes) for sp in ("train", "valid", "test")}
        self.assertGreater(share["test"], 0.05)
        self.assertGreater(share["valid"], 0.05)
        self.assertGreater(share["train"], 0.6)
        self.assertEqual(out, prep.assign_scenes(sizes, [f"s{i}" for i in range(len(sizes))]))

    def test_keeper_prefers_test_then_valid(self):
        splits = ["train", "valid", "test", "train"]
        names = ["t1", "v1", "x1", "t0"]
        self.assertEqual(prep.keeper([0, 1, 2, 3], splits, names), 2)
        self.assertEqual(prep.keeper([0, 1, 3], splits, names), 1)
        self.assertEqual(prep.keeper([0, 3], splits, names), 3)


class EndToEnd(unittest.TestCase):
    def test_prepare_a_small_zip(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            zpath = tmp / "raw.zip"
            r = prep.ROOT
            with zipfile.ZipFile(zpath, "w") as z:
                z.writestr(f"{r}train/images/a.jpg", _jpeg(1))
                z.writestr(f"{r}train/labels/a.txt", "1 0.5 0.5 0.2 0.2\n4 0.1 0.1 0.3 0.1 0.3 0.4 0.1 0.4\n")
                z.writestr(f"{r}train/images/dup.jpg", _jpeg(3))         # same bytes as the test image
                z.writestr(f"{r}train/labels/dup.txt", "0 0.5 0.5 0.2 0.2\n")
                z.writestr(f"{r}valid/images/v.jpg", _jpeg(2))
                z.writestr(f"{r}valid/labels/v.txt", "9 0.5 0.5 0.2 0.2\n5 0.5 0.5 0.2 0.2\n")
                z.writestr(f"{r}test/images/t.jpg", _jpeg(3))
                z.writestr(f"{r}test/labels/t.txt", "0 0.5 0.5 0.2 0.2\n")
                z.writestr(f"__MACOSX/{r}train/images/._a.jpg", b"junk")
            out = tmp / "out"
            rep = prep.prepare(zpath, out, check_md5=False)

            self.assertEqual(rep.images_in, {"train": 2, "valid": 1, "test": 1})
            self.assertEqual(rep.dropped["train"], 1)
            self.assertEqual(rep.images_out, {"train": 1, "valid": 1, "test": 1})
            self.assertEqual(rep.cross_split_groups, 1)
            self.assertEqual((rep.polygons, rep.bad_rows), (1, 1))
            # sorted entries: test/t 0, train/a 1, train/dup 2, valid/v 3 - files are named by that index
            manifest = (out / "manifest.csv").read_text(encoding="utf-8").splitlines()
            self.assertEqual(manifest, ["file,split,published_split,original", '00000,test,test,"t.jpg"',
                                        '00001,train,train,"a.jpg"', '00003,valid,valid,"v.jpg"'])
            self.assertFalse((out / "train" / "images" / "00002.jpg").exists())
            self.assertTrue((out / "test" / "images" / "00000.jpg").exists())
            rows = (out / "train" / "labels" / "00001.txt").read_text().splitlines()
            self.assertEqual(rows, ["1 0.500000 0.500000 0.200000 0.200000", "4 0.200000 0.250000 0.200000 0.300000"])
            self.assertEqual((out / "valid" / "labels" / "00003.txt").read_text().splitlines(),
                             ["5 0.500000 0.500000 0.200000 0.200000"])
            cfg = yaml.safe_load((out / "kitchen-ppe.yaml").read_text(encoding="utf-8"))
            self.assertEqual(cfg["names"][5], "no_hairnet")
            self.assertTrue(Path(cfg["path"]).is_absolute())

    def test_a_video_split_frame_by_frame_is_reunited(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            zpath = tmp / "raw.zip"
            r = prep.ROOT
            with zipfile.ZipFile(zpath, "w") as z:      # one video, frames in all three splits
                for k, split in enumerate(("train", "train", "valid", "test")):
                    z.writestr(f"{r}{split}/images/clip_mp4-{k}_jpg.rf.{k}.jpg", _jpeg(10 + k))
                    z.writestr(f"{r}{split}/labels/clip_mp4-{k}_jpg.rf.{k}.txt", "0 0.5 0.5 0.2 0.2\n")
            rep = prep.prepare(zpath, tmp / "out", check_md5=False)
            target = prep.assign_scenes([4], ["x"])[0]
            self.assertEqual(target, "train")
            self.assertEqual(rep.images_out, {target: 4})
            self.assertEqual(sum(rep.dropped.values()), 0)                  # frames are moments, all kept
            self.assertEqual(rep.moved, 2)
            self.assertEqual(len(list((tmp / "out" / target / "labels").glob("*.txt"))), 4)


class OneCopyPerPicture(unittest.TestCase):
    D = 0x0F0F0F0F0F0F0F0F   # a hash with detail: 32 of 64 bits set

    @staticmethod
    def keep(hashes, names, md5s=None):
        from kitchen_ppe.training.unique import keep_one_per_picture
        h8 = [Duplicates._h8(h) for h in hashes]
        return keep_one_per_picture(md5s or [str(i) for i in range(len(hashes))], h8, names)

    def test_identical_and_same_name_copies_are_left_out(self):
        D = self.D
        names = ["x_jpg.rf.1.jpg", "y_jpg.rf.2.jpg", "x_jpg.rf.3.jpg", "100_jpg.rf.4.jpg", "100_jpg.rf.5.jpg"]
        hashes = [D, D ^ 0xFFFFF, D ^ 0xFF, D ^ 0xF0F0, D ^ 0xF0F0 ^ 0xFFFFF]
        # 1 is byte-identical to 0; 2 has 0's name, 8 bits off; 4 shares 3's generic name but is 20 bits off
        self.assertEqual(self.keep(hashes, names, ["a", "a", "c", "d", "e"]), [0, 3, 4])

    def test_near_copies_under_another_name(self):
        D = self.D
        self.assertEqual(self.keep([D, D ^ 0b111], ["p.jpg", "q.jpg"]), [0])
        self.assertEqual(self.keep([D, D ^ 0b1111], ["p.jpg", "q.jpg"]), [0, 1])

    def test_video_frames_are_kept_unless_copies_of_the_same_frame(self):
        D = self.D
        names = ["Frame_12_802_108_jpg.rf.a.jpg", "Frame_12_802_109_jpg.rf.b.jpg", "Frame_12_802_108_jpg.rf.c.jpg"]
        # a fixed camera: two moments 1 bit apart are both kept; the copy of frame 108 is not
        self.assertEqual(self.keep([D, D ^ 1, D ^ 0b11], names), [0, 1])

    def test_flat_images_are_not_matched_on_their_hash(self):
        self.assertEqual(self.keep([0, 0b111], ["white1.jpg", "white2.jpg"]), [0, 1])

    def test_no_chains(self):
        D = self.D
        # 1 is 3 bits from 0 (a copy, left out); 2 is 3 bits from 1 but 6 from 0, so it is kept
        self.assertEqual(self.keep([D, D ^ 0b111, D ^ 0b111111], ["p.jpg", "q.jpg", "r.jpg"]), [0, 2])


class EvaluationHelpers(unittest.TestCase):
    def test_labels_become_pixel_detections(self):
        from kitchen_ppe.training.evaluate import labelled
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "x.txt"
            p.write_text("5 0.5 0.25 0.1 0.1\n", encoding="utf-8")
            (d,) = labelled(p, prep.NAMES, 640, 640)
        self.assertEqual(d.cls, "no_hairnet")
        self.assertEqual(tuple(round(v) for v in d.box), (288, 128, 352, 192))

    def test_score_rates(self):
        from kitchen_ppe.training.evaluate import Score
        s = Score()
        for truth, verdict in [("missing", "fail")] * 3 + [("missing", "none"), ("worn", "pass"), ("worn", "fail")]:
            s.add(truth, verdict)
        r = s.row()
        self.assertEqual((r["missing"], r["worn"]), (4, 2))
        self.assertAlmostEqual(r["catch"], 0.75)
        self.assertAlmostEqual(r["false_alarm"], 0.5)
        self.assertAlmostEqual(r["precision"], 0.75)
        self.assertAlmostEqual(r["decided"], 5 / 6)


if __name__ == "__main__":
    unittest.main()
