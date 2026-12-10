"""Record a labelled clip from the kitchen camera for fine-tuning (plan §5, step 2).

    python -m kitchen_ppe.training.record --clip G --minutes 3.5     # clear gloves on both hands
    python -m kitchen_ppe.training.record --clip B --minutes 3.5     # both hands bare

One clip = one known state, so its frames can be labelled automatically: every hand in clip G is
a glove, every hand in clip B is bare. Never mix states inside one clip.

Uses the camera in configs/.env. For an `.../Channels/1NN` source (Hikvision style) it records
the main stream (channel 101: full resolution) whatever sub-stream the app uses; --keep-stream
records the configured stream as it is. Reads every frame, so the stream never lags, and saves one
JPEG every --every seconds:

    kitchen_ppe/training/site/raw/<session>/<clip>/<HHMMSS_mmm>.jpg     (gitignored)

<session> defaults to today's date plus --tag, so a second round at another time of day goes in a
separate session and can be held out for testing.
"""
from __future__ import annotations

import argparse
import os
import re
import time
from pathlib import Path

import cv2

from kitchen_ppe.backend.cameras.config import CameraConfig

HERE = Path(__file__).resolve().parent
SITE = HERE / "site" / "raw"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--clip", required=True, help="the clip's known state, e.g. G (gloves) or B (bare hands)")
    ap.add_argument("--minutes", type=float, default=3.5)
    ap.add_argument("--every", type=float, default=0.5, help="seconds between saved frames")
    ap.add_argument("--session", help="folder for this round (default: today's date + --tag)")
    ap.add_argument("--tag", default="", help="appended to the default session name, e.g. am / pm")
    ap.add_argument("--keep-stream", action="store_true", help="record the configured stream, not the main one")
    args = ap.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9_-]+", args.clip):
        raise SystemExit("--clip: letters, digits, - and _ only")

    cam = CameraConfig.load()
    src = cam.opencv_source()
    if isinstance(src, str) and not args.keep_stream:
        src = re.sub(r"(/Channels/\d)\d\d\b", r"\g<1>01", src)
    session = args.session or time.strftime("%Y-%m-%d") + (f"-{args.tag}" if args.tag else "")
    out = SITE / session / args.clip
    out.mkdir(parents=True, exist_ok=True)

    os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", cam.ffmpeg_capture_options())
    cap = cv2.VideoCapture(src, cv2.CAP_FFMPEG) if isinstance(src, str) else cv2.VideoCapture(src)
    if not cap.isOpened():
        raise SystemExit(f"cannot open {cam.safe_source}")
    end = time.time() + args.minutes * 60
    next_save, saved, failed, shape = 0.0, 0, 0, None
    print(f"recording clip {args.clip} for {args.minutes} min -> {out}", flush=True)
    try:
        while time.time() < end:
            ok, frame = cap.read()
            if not ok:
                failed += 1
                if failed > 50:
                    raise SystemExit("camera stopped sending frames")
                continue
            now = time.time()
            if now >= next_save:
                name = time.strftime("%H%M%S", time.localtime(now)) + f"_{int(now * 1000) % 1000:03d}.jpg"
                cv2.imwrite(str(out / name), frame, [cv2.IMWRITE_JPEG_QUALITY, 92])
                saved, shape = saved + 1, frame.shape[:2]
                next_save = now + args.every
                if saved % 40 == 0:
                    print(f"  {saved} frames, {int(end - now)} s left", flush=True)
    except KeyboardInterrupt:
        print("stopped early")
    finally:
        cap.release()
    h, w = shape or (0, 0)
    print(f"done: {saved} frames ({w}x{h}) in {out}", flush=True)


if __name__ == "__main__":
    main()
