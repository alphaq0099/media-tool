"""Engine screens for the v2 session shell.

The factory is deliberately tiny: adding a screen is one branch, and every
screen receives the same session view so inputs, settings, planning and jobs
go through one path.
"""
from __future__ import annotations

from typing import Any


def make_screen(view: Any):
    if view.state.engine_id == "images":
        from .images import ImagesScreen

        return ImagesScreen(view)
    from .placeholder import PlaceholderScreen

    return PlaceholderScreen(view)
