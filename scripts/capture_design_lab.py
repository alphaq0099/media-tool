"""Render the v2 style lab and compare it with a prototype screenshot.

    python scripts/capture_design_lab.py --theme dark --out artifacts/lab/dark.png
    python scripts/capture_design_lab.py --theme dark --ref prototypes/redesign-v2/shots/01-images-dark.png

With ``--ref`` the script writes ``<out>-side.png`` (reference | render) and
``<out>-diff.png`` (differing pixels in red) next to the render and prints a
JSON report. The exit code is 0 even when the gate fails, so the report can be
read by a workflow; pass ``--check`` to fail instead.

The prototype screenshots are browser renders, so text can never match pixel
for pixel: Chromium lays glyphs out with fractional advances and Qt's font
engine rounds them, which shifts later words in a string by a few pixels. The
report therefore separates two numbers:

* ``structure_pct`` - changed pixels outside text/icon ink. This is the gate
  (2% by default) because it measures layout, colour, borders and geometry.
* ``content_pct`` / ``text_changed_pct`` - the raw difference, almost all of
  which is font rasterisation in the ink mask.

The transient toast in the reference is masked by default.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

# The prototype hint toast sits over the session head; it is not part of the UI.
TOAST_WIDTH = 400
TOAST_TOP = 54
TOAST_HEIGHT = 46
# Workspace: right of the rail, below the title bar, above the activity strip.
CONTENT_TOP = 48
CONTENT_LEFT = 52
CONTENT_BOTTOM = 39


def default_masks(size: tuple[int, int]) -> list[tuple[int, int, int, int]]:
    return [(size[0] // 2 - TOAST_WIDTH // 2, TOAST_TOP, TOAST_WIDTH, TOAST_HEIGHT)]


def parse_mask(spec: str) -> tuple[int, int, int, int]:
    try:
        x, y, width, height = (int(part) for part in spec.split(","))
    except ValueError as error:
        raise argparse.ArgumentTypeError("masks look like x,y,w,h") from error
    if width <= 0 or height <= 0:
        raise argparse.ArgumentTypeError("mask width and height must be positive")
    return x, y, width, height


def render(theme: str, size: tuple[int, int], out: Path, activity: str) -> tuple[int, int]:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    os.environ.setdefault("QT_SCALE_FACTOR", "1")
    from PySide6.QtWidgets import QApplication

    from media_tool.design.fonts import ensure_fonts, font
    from media_tool.lab.window import LabWindow

    app = QApplication.instance() or QApplication(sys.argv[:1])
    ensure_fonts()
    app.setFont(font(13))
    window = LabWindow(theme, size)
    if activity == "expanded":
        window.activity.set_expanded(True)
    try:
        return window.render(out)
    finally:
        window.close()


def _peak(diff):
    from PIL import ImageChops

    red, green, blue = diff.split()
    return ImageChops.lighter(ImageChops.lighter(red, green), blue)


def _changed_mask(diff, tolerance: int):
    """Return an L-mode mask that is 255 where any channel moved more than tolerance."""
    return _peak(diff).point(lambda value: 255 if value > tolerance else 0, mode="L")


def _ink_mask(image):
    """Approximate glyph/icon coverage: anything that differs from its neighbourhood.

    Chromium and Qt rasterise the same string differently (fractional advances
    versus integer ones), so text can never match pixel for pixel. Marking the
    ink lets the report separate "the design moved" from "the font hinted
    differently".
    """
    from PIL import ImageChops, ImageFilter

    local = image.filter(ImageFilter.MedianFilter(5))
    mask = _peak(ImageChops.difference(image, local)).point(
        lambda value: 255 if value > 10 else 0, mode="L"
    )
    return mask.filter(ImageFilter.MaxFilter(3))


def compare(
    reference: Path,
    rendered: Path,
    *,
    tolerance: int,
    masks: list[tuple[int, int, int, int]],
    gate: float,
    theme: str,
    size: tuple[int, int],
) -> dict:
    from PIL import Image, ImageChops, ImageStat

    ref = Image.open(reference).convert("RGB")
    lab = Image.open(rendered).convert("RGB")
    if ref.size != lab.size:
        raise SystemExit(f"size mismatch: reference {ref.size}, render {lab.size}")

    width, height = ref.size
    diff = ImageChops.difference(ref, lab)
    changed = _changed_mask(diff, tolerance)
    ink = ImageChops.lighter(_ink_mask(ref), _ink_mask(lab))

    masked_area = 0
    for x, y, mask_width, mask_height in masks:
        box = (max(0, x), max(0, y), min(width, x + mask_width), min(height, y + mask_height))
        if box[2] <= box[0] or box[3] <= box[1]:
            continue
        changed.paste(0, box)
        ink.paste(0, box)
        diff.paste((0, 0, 0), box)
        masked_area += (box[2] - box[0]) * (box[3] - box[1])

    total = width * height - masked_area
    changed_pixels = changed.histogram()[255]
    structure = ImageChops.subtract(changed, ink)
    ink_changed = ImageChops.multiply(changed, ink)

    content = (CONTENT_LEFT, CONTENT_TOP, width, height - CONTENT_BOTTOM)
    content_total = (content[2] - content[0]) * (content[3] - content[1])
    for x, y, mask_width, mask_height in masks:
        overlap_width = max(0, min(content[2], x + mask_width) - max(content[0], x))
        overlap_height = max(0, min(content[3], y + mask_height) - max(content[1], y))
        content_total -= overlap_width * overlap_height
    content_changed = changed.crop(content).histogram()[255]
    structure_changed = structure.crop(content).histogram()[255]
    ink_pixels = ink_changed.crop(content).histogram()[255]
    ink_share = ink.crop(content).histogram()[255]

    # Mean absolute channel error, ignoring masked pixels.
    channel_sum = sum(ImageStat.Stat(diff).sum)
    mean_error = channel_sum / max(total * 3, 1)

    changed_pct = 100.0 * changed_pixels / max(total, 1)
    content_pct = 100.0 * content_changed / max(content_total, 1)
    structure_pct = 100.0 * structure_changed / max(content_total, 1)
    ink_pct = 100.0 * ink_pixels / max(content_total, 1)

    heat = lab.point(lambda value: value // 5)
    heat.paste((235, 168, 72), (0, 0, width, height), ink_changed)
    heat.paste((245, 96, 96), (0, 0, width, height), structure)
    side = Image.new("RGB", (width * 2 + 4, height), (10, 12, 14))
    side.paste(ref, (0, 0))
    side.paste(lab, (width + 4, 0))
    side.save(rendered.with_name(rendered.stem + "-side.png"))
    heat.save(rendered.with_name(rendered.stem + "-diff.png"))

    return {
        "theme": theme,
        "size": list(size),
        "reference": str(reference),
        "rendered": str(rendered),
        "tolerance": tolerance,
        "masks": [list(mask) for mask in masks],
        "changed_pixels": changed_pixels,
        "changed_pct": round(changed_pct, 3),
        "content_changed_pixels": content_changed,
        "content_pct": round(content_pct, 3),
        "structure_changed_pixels": structure_changed,
        "structure_pct": round(structure_pct, 3),
        "text_changed_pct": round(ink_pct, 3),
        "text_share_pct": round(100.0 * ink_share / max(content_total, 1), 2),
        "mean_abs_error": round(mean_error, 2),
        "gate_pct": gate,
        "gate_mode": "structure",
        "pass": structure_pct <= gate,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--theme", choices=("dark", "light"), default="dark")
    parser.add_argument("--size", default="1440x900")
    parser.add_argument("--out", help="PNG path (default: artifacts/lab/<theme>-<size>.png)")
    parser.add_argument("--ref", help="prototype screenshot to diff against")
    parser.add_argument("--mask", action="append", type=parse_mask, default=[], help="x,y,w,h")
    parser.add_argument("--no-default-masks", action="store_true")
    parser.add_argument("--tolerance", type=int, default=18)
    parser.add_argument("--gate", type=float, default=2.0, help="content diff budget in percent")
    parser.add_argument("--check", action="store_true", help="exit 1 when the gate fails")
    parser.add_argument("--activity", choices=("collapsed", "expanded"), default="collapsed")
    args = parser.parse_args(argv)

    try:
        size = tuple(int(part) for part in args.size.lower().split("x", 1))
        if len(size) != 2:
            raise ValueError
    except ValueError:
        parser.error("--size must look like 1440x900")

    out = Path(args.out) if args.out else ROOT / "artifacts" / "lab" / f"{args.theme}-{args.size}.png"
    out = out.resolve()
    actual = render(args.theme, size, out, args.activity)
    print(f"rendered {out} {actual[0]}x{actual[1]}", flush=True)

    if not args.ref:
        return 0

    masks = [] if args.no_default_masks else default_masks(size)
    masks.extend(args.mask)
    report = compare(
        Path(args.ref).resolve(),
        out,
        tolerance=args.tolerance,
        masks=masks,
        gate=args.gate,
        theme=args.theme,
        size=size,
    )
    report_path = out.with_suffix(".json")
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    if args.check and not report["pass"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
