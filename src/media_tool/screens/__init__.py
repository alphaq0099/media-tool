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
    if view.state.engine_id == "video":
        from .video import VideoScreen

        return VideoScreen(view)
    if view.state.engine_id == "audio":
        from .audio import AudioScreen

        return AudioScreen(view)
    if view.state.engine_id == "documents":
        from .documents import DocumentsScreen

        return DocumentsScreen(view)
    if view.state.engine_id == "archives":
        from .archives import ArchivesScreen

        return ArchivesScreen(view)
    if view.state.engine_id == "rename":
        from .rename import RenameScreen

        return RenameScreen(view)
    if view.state.engine_id == "folders":
        from .folders import FoldersScreen

        return FoldersScreen(view)
    if view.state.engine_id == "misc":
        from .misc import MiscScreen

        return MiscScreen(view)
    if view.state.engine_id == "workflow":
        from .workflow import WorkflowScreen

        return WorkflowScreen(view)
    if view.state.engine_id == "live_archive":
        from .live_archive import LiveArchiveScreen

        return LiveArchiveScreen(view)
    record = None
    registry = getattr(view.shell, "registry", None)
    if registry is not None:
        record = registry.get(view.state.engine_id)
    if record is not None and record.runtime == "script" and record.kind.value == "batch":
        from .schema import SchemaScreen

        return SchemaScreen(view)
    from .placeholder import PlaceholderScreen

    return PlaceholderScreen(view)
