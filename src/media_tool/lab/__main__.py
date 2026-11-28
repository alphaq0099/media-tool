"""Entry point: `python -m media_tool.lab [--screenshot PATH]`."""
from __future__ import annotations

import argparse
import os
import sys


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Media Tool v2 style lab")
    parser.add_argument("--theme", choices=("dark", "light"), default="dark")
    parser.add_argument("--size", default="1440x900", help="window size, e.g. 1440x900")
    parser.add_argument("--screenshot", help="render offscreen to this PNG and exit")
    args = parser.parse_args(argv)

    if args.screenshot:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        os.environ.setdefault("QT_SCALE_FACTOR", "1")

    from PySide6.QtWidgets import QApplication

    from ..design.fonts import ensure_fonts, font
    from .window import LabWindow

    try:
        width, height = (int(part) for part in args.size.lower().split("x", 1))
    except ValueError:
        parser.error("--size must look like 1440x900")

    app = QApplication.instance() or QApplication(sys.argv[:1])
    ensure_fonts()
    app.setFont(font(13))
    window = LabWindow(args.theme, (width, height))

    if args.screenshot:
        actual = window.render(args.screenshot)
        print(f"{args.screenshot} {actual[0]}x{actual[1]} theme={args.theme}")
        return 0

    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
