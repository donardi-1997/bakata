#!/usr/bin/env python3
"""Prepare the home hero scenes for the Bakatá theme.

Crops, resizes and compresses each source to the exact size and weight the theme expects
(see docs/homepage-hero.md). Requires Pillow. One --variant per file:

  python scripts/prepare-home-hero-image.py --slot fuente \\
      --variant desktop=a.png --variant laptop=b.png --variant tablet=c.png --variant mobile=d.png
"""
import argparse
import io
import os
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageOps

THEME_IMAGES = Path(__file__).resolve().parent.parent / "wp-content/themes/bakata/assets/images/home"
SLOTS = ("fuente", "regadera", "cojin")
FIRST_SLOT = "fuente"  # eager image: CI measures it against a 128 KB budget
LAZY_FACTOR = 1.75     # later slides load lazily, so detailed textures may weigh more
# variant -> ((width, height), max KB, vertical crop anchor: 0 top .. 1 bottom)
TARGETS = {
    "desktop": ((1600, 901), 120, 0.5),    # frame 1104x622, viewport >= 1200 px
    "laptop": ((1290, 879), 110, 0.5),     # frame 860x586, 901-1199 px
    "tablet": ((968, 1136), 110, 0.5),     # frame 645x757, 601-900 px
    "mobile": ((652, 1804), 110, 0.5),     # frame 326x902, <= 600 px
    "portrait": ((900, 1125), 125, 1.0),   # right half of the "right" layout
}
MAX_CROP = 0.03  # a larger ratio difference is reported: the crop may cut the product


def crop_to_aspect(im: Image.Image, size, anchor_y: float) -> Image.Image:
    tw, th = size
    w, h = im.size
    if w * th > h * tw:  # too wide: crop sides, centred
        nw = round(h * tw / th)
        left = (w - nw) // 2
        return im.crop((left, 0, left + nw, h))
    nh = round(w * th / tw)  # too tall: crop top/bottom using the vertical anchor
    top = round((h - nh) * anchor_y)
    return im.crop((0, top, w, top + nh))


def encode(im: Image.Image, limit_kb: int) -> bytes:
    for quality in range(82, 39, -3):
        buf = io.BytesIO()
        im.save(buf, "WEBP", quality=quality, method=6)
        if buf.tell() <= limit_kb * 1024:
            return buf.getvalue()
    raise ValueError(f"cannot fit {limit_kb} KB even at quality 40; use a simpler or smaller source")


def ratio_gap(source_size, target_size) -> float:
    target = target_size[0] / target_size[1]
    return abs(source_size[0] / source_size[1] - target) / target


def prepare(slot: str, variants: dict, out_dir: Path, anchor: float | None = None) -> list:
    """Write one file per variant; returns (name, size, bytes, ratio gap)."""
    if slot not in SLOTS or not variants or any(v not in TARGETS for v in variants):
        raise ValueError("unknown slot or variant")
    ready = []
    for variant, source in variants.items():
        size, limit_kb, default_anchor = TARGETS[variant]
        if slot != FIRST_SLOT:
            limit_kb = int(limit_kb * LAZY_FACTOR)
        with Image.open(source) as raw:
            upright = ImageOps.exif_transpose(raw).convert("RGB")  # phone photos store the rotation apart
        gap = ratio_gap(upright.size, size)
        im = crop_to_aspect(upright, size, default_anchor if anchor is None else anchor).resize(size, Image.LANCZOS)
        ready.append((f"hero-{slot}-{variant}.webp", size, encode(im, limit_kb), gap))
    # Write only after every variant fits and every destination is replaceable; all files change or none does.
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, *_ in ready:
        if (out_dir / name).exists() and not (out_dir / name).is_file():
            raise ValueError(f"{name} exists and is not a file")
    staged, replaced = [], []
    try:
        for name, _, data, _ in ready:
            handle, temp = tempfile.mkstemp(dir=out_dir, prefix=".hero-", suffix=".tmp")
            staged.append((temp, out_dir / name))
            with os.fdopen(handle, "wb") as stream:
                stream.write(data)
            os.chmod(temp, 0o644)
        for temp, target in staged:
            aside = Path(temp + ".old") if target.exists() else None
            if aside:
                os.replace(target, aside)
            replaced.append((target, aside))
            os.replace(temp, target)
    except OSError:  # for example a file open in another program: put the originals back
        for target, aside in replaced:
            if aside:
                os.replace(aside, target)
            else:
                target.unlink(missing_ok=True)
        raise
    else:
        for _, aside in replaced:
            if aside:
                aside.unlink()
    finally:
        for temp, _ in staged:
            Path(temp).unlink(missing_ok=True)
    return [(name, size, len(data), gap) for name, size, data, gap in ready]


def variant_arg(value: str):
    name, sep, path = value.partition("=")
    if not sep or name not in TARGETS or not path:
        raise argparse.ArgumentTypeError(f"expected VARIANT=FILE with VARIANT in {', '.join(TARGETS)}")
    return name, Path(path)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--slot", required=True, choices=SLOTS)
    ap.add_argument("--variant", required=True, action="append", type=variant_arg, metavar="VARIANT=FILE")
    ap.add_argument("--out", type=Path, default=THEME_IMAGES)
    ap.add_argument("--anchor", type=float, help="vertical crop: 0 keeps the top, 1 the bottom")
    args = ap.parse_args(argv)
    try:
        if len(dict(args.variant)) != len(args.variant):
            raise ValueError("a variant was given twice")
        if args.anchor is not None and not 0 <= args.anchor <= 1:
            raise ValueError("--anchor must be between 0 and 1")
        for name, size, size_bytes, gap in prepare(args.slot, dict(args.variant), args.out, args.anchor):
            note = f"  WARNING: cropped {gap:.0%}, check the product" if gap > MAX_CROP else ""
            print(f"{name}  {size[0]}x{size[1]}  {size_bytes / 1024:.1f} KB{note}")
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
