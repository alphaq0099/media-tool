"""Shared background thumbnail decoding (images, video frames, PDF page 1).

Uses a bounded 64 MiB LRU cache and stops decoding immediately whenever the
owning widget is hidden or destroyed.
"""
from __future__ import annotations

import threading
from collections import OrderedDict
import subprocess
import threading
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QObject, QThread, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import QWidget

MAX_THUMB_CACHE_BYTES = 64 * 1024 * 1024
THUMB_DECODE_SIZE = (272, 184)

_VIDEO_SUFFIXES = frozenset({
    ".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v", ".wmv", ".flv",
    ".mpg", ".mpeg", ".ts", ".mts", ".m2ts", ".3gp", ".ogv",
})
_IMAGE_SUFFIXES = frozenset({
    ".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff",
})


def _decode_image(path: str) -> QImage | None:
    try:
        from PIL import Image, ImageOps
    except Exception:
        return None
    try:
        with Image.open(path) as img:
            img = ImageOps.exif_transpose(img)
            img.thumbnail(THUMB_DECODE_SIZE)
            rgba = img.convert("RGBA")
            data = rgba.tobytes("raw", "RGBA")
            return QImage(
                data, rgba.width, rgba.height,
                rgba.width * 4, QImage.Format.Format_RGBA8888,
            ).copy()
    except Exception:
        return None


def _decode_video(path: str) -> QImage | None:
    try:
        from ..tool_paths import resolve_tool
    except Exception:
        return None
    ffmpeg = resolve_tool("ffmpeg")
    if not ffmpeg:
        return None
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    for seek in ("1", "0"):
        try:
            proc = subprocess.run(
                [
                    ffmpeg, "-hide_banner", "-loglevel", "error",
                    "-ss", seek, "-i", path,
                    "-frames:v", "1",
                    "-vf", f"scale={THUMB_DECODE_SIZE[0]}:-2",
                    "-f", "image2pipe", "-vcodec", "png", "-",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=6,
                creationflags=flags,
            )
            if proc.returncode == 0 and proc.stdout:
                img = QImage.fromData(proc.stdout, "PNG")
                if not img.isNull():
                    return img
        except (OSError, subprocess.SubprocessError):
            continue
    return None


# PDFium is not thread-safe; concurrent calls from ThumbnailWorker and
# PdfPagesWorker corrupt the C heap (Windows fatal 0xc0000374).
PDFIUM_LOCK = threading.Lock()


def _decode_pdf(path: str) -> QImage | None:
    try:
        import pypdfium2 as pdfium
    except Exception:
        return None
    with PDFIUM_LOCK:
        doc = None
        try:
            doc = pdfium.PdfDocument(path)
            if len(doc) < 1:
                return None
            page = doc[0]
            width, height = page.get_size()
            scale = min(
                THUMB_DECODE_SIZE[0] / max(1.0, width),
                THUMB_DECODE_SIZE[1] / max(1.0, height),
            )
            bitmap = page.render(scale=max(0.1, scale))
            pil = bitmap.to_pil()
            rgba = pil.convert("RGBA")
            data = rgba.tobytes("raw", "RGBA")
            return QImage(
                data, rgba.width, rgba.height,
                rgba.width * 4, QImage.Format.Format_RGBA8888,
            ).copy()
        except Exception:
            return None
        finally:
            if doc is not None:
                try:
                    doc.close()
                except Exception:
                    pass


def _decode_audio(path: str) -> QImage | None:
    """Extract embedded cover art from an audio file via ffmpeg, if present."""
    try:
        from ..tool_paths import resolve_tool
    except Exception:
        return None
    ffmpeg = resolve_tool("ffmpeg")
    if not ffmpeg:
        return None
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            [
                ffmpeg, "-hide_banner", "-loglevel", "error",
                "-i", path, "-an", "-map", "0:v:0", "-frames:v", "1",
                "-vf", f"scale={THUMB_DECODE_SIZE[0]}:-2",
                "-f", "image2pipe", "-vcodec", "png", "-",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=5,
            creationflags=flags,
        )
        if proc.returncode == 0 and proc.stdout:
            img = QImage.fromData(proc.stdout, "PNG")
            if not img.isNull():
                return img
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def decode_thumbnail(path: str, kind: str = "auto") -> QImage | None:
    suffix = Path(path).suffix.lower()
    if kind == "audio":
        return _decode_audio(path)
    if kind == "video" or (kind == "auto" and suffix in _VIDEO_SUFFIXES):
        return _decode_video(path)
    if kind == "document" and suffix == ".pdf":
        return _decode_pdf(path)
    if kind == "image" or suffix in _IMAGE_SUFFIXES:
        return _decode_image(path)
    if suffix == ".pdf":
        return _decode_pdf(path)
    return None


class ThumbnailWorker(QThread):
    ready = Signal(str, QImage)

    def __init__(self, paths: list[str], kind: str = "auto", parent: QObject | None = None):
        super().__init__(parent)
        self._paths = list(paths)
        self._kind = kind
        self._stop = threading.Event()

    def cancel(self) -> None:
        self._stop.set()
        try:
            self.requestInterruption()
        except RuntimeError:
            pass

    def run(self) -> None:  # noqa: N802
        for path in self._paths:
            if self._stop.is_set() or self.isInterruptionRequested():
                return
            img = decode_thumbnail(path, self._kind)
            if img is not None and not img.isNull():
                if not self._stop.is_set() and not self.isInterruptionRequested():
                    self.ready.emit(path, img)


class ThumbnailLoader:
    """Manages a 64 MiB LRU cache and one cancellable background worker."""

    def __init__(
        self,
        owner: QWidget,
        view,
        kind: str,
        on_ready: Callable[[str, QPixmap], None],
    ):
        self._owner = owner
        self._view = view
        self._kind = kind
        self._on_ready = on_ready
        self._cache: OrderedDict[str, tuple[QPixmap, int]] = OrderedDict()
        self._bytes = 0
        self._worker: ThumbnailWorker | None = None
        self._visible_paths: list[str] = []
        owner.destroyed.connect(self.stop)

    def get(self, path: str) -> QPixmap | None:
        entry = self._cache.get(path)
        if entry is None:
            return None
        self._cache.move_to_end(path)
        return entry[0]

    def load(self, paths: list[str]) -> None:
        self._visible_paths = list(paths)
        self.stop()
        if not self._owner.isVisible():
            return
        missing = [p for p in paths if p not in self._cache]
        if not missing:
            return
        worker = ThumbnailWorker(missing, self._kind, self._owner)
        worker.ready.connect(self._handle_ready)
        worker.finished.connect(lambda w=worker: self._done(w))
        self._worker = worker
        if hasattr(self._view, "track"):
            self._view.track(worker)
        worker.start()

    def resume(self) -> None:
        if self._visible_paths:
            self.load(self._visible_paths)

    def stop(self) -> None:
        worker = self._worker
        if worker is not None:
            self._worker = None
            try:
                worker.cancel()
                worker.wait(500)
            except RuntimeError:
                pass

    def _done(self, worker: ThumbnailWorker) -> None:
        if self._worker is worker:
            self._worker = None

    def _handle_ready(self, path: str, image: QImage) -> None:
        if image.isNull():
            return
        pixmap = QPixmap.fromImage(image)
        cost = max(1, image.sizeInBytes())
        previous = self._cache.pop(path, None)
        if previous is not None:
            self._bytes -= previous[1]
        self._cache[path] = (pixmap, cost)
        self._bytes += cost
        while self._cache and self._bytes > MAX_THUMB_CACHE_BYTES:
            _old_key, (_old_pix, old_cost) = self._cache.popitem(last=False)
            self._bytes -= old_cost
        self._on_ready(path, pixmap)


def _format_duration(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def _format_fps(rate_text: str) -> str:
    try:
        if "/" in rate_text:
            num, den = rate_text.split("/", 1)
            val = float(num) / float(den)
        else:
            val = float(rate_text)
        if val <= 0:
            return ""
        return f"{val:.0f} fps" if abs(val - round(val)) < 0.05 else f"{val:.2f} fps"
    except (ValueError, ZeroDivisionError):
        return ""


def _gcd_ratio(w: int, h: int) -> str:
    import math
    if w <= 0 or h <= 0:
        return "—"
    g = math.gcd(w, h)
    rw, rh = w // g, h // g
    if rw > 32 or rh > 32:
        return f"{w / h:.2f}:1"
    return f"{rw}:{rh}"


def probe_video_meta(path: str) -> dict[str, str]:
    """Read resolution, codec, fps, bitrate, stream counts, duration, and extras via ffprobe."""
    import json

    empty = {"resolution": "—", "codec": "—", "fps": "—", "bitrate": "—",
             "streams": "—", "duration": "—", "aspect": "—",
             "container": "—", "audio": "—"}
    try:
        from ..tool_paths import resolve_tool
    except Exception:
        return empty
    ffprobe = resolve_tool("ffprobe")
    if not ffprobe:
        return empty
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            [
                ffprobe, "-v", "error", "-print_format", "json",
                "-show_format", "-show_streams", path,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=6,
            creationflags=flags,
        )
        if proc.returncode != 0 or not proc.stdout:
            return empty
        data = json.loads(proc.stdout.decode("utf-8", errors="replace"))
    except (OSError, subprocess.SubprocessError, ValueError):
        return empty

    streams = data.get("streams") or []
    fmt = data.get("format") or {}
    v_streams = [s for s in streams if s.get("codec_type") == "video"]
    a_streams = [s for s in streams if s.get("codec_type") == "audio"]
    s_streams = [s for s in streams if s.get("codec_type") == "subtitle"]

    resolution = "—"
    aspect = "—"
    v_codec = ""
    fps = ""
    if v_streams:
        vs = v_streams[0]
        w, h = int(vs.get("width") or 0), int(vs.get("height") or 0)
        if w and h:
            resolution = f"{w} × {h}"
            dar = str(vs.get("display_aspect_ratio") or "")
            aspect = dar if dar and dar != "0:1" else _gcd_ratio(w, h)
        raw_vc = str(vs.get("codec_name") or "").upper()
        v_codec = {"H264": "H.264", "HEVC": "HEVC", "VP9": "VP9", "AV1": "AV1"}.get(raw_vc, raw_vc)
        fps = _format_fps(str(vs.get("r_frame_rate") or vs.get("avg_frame_rate") or ""))
    a_codec = str(a_streams[0].get("codec_name") or "").upper() if a_streams else ""
    codec = " / ".join(part for part in (v_codec, a_codec) if part) or "—"

    audio_detail = "—"
    if a_streams:
        ast = a_streams[0]
        parts = []
        if a_codec:
            parts.append(a_codec)
        sr = int(ast.get("sample_rate") or 0)
        if sr:
            parts.append(f"{sr / 1000:g} kHz")
        ch = int(ast.get("channels") or 0)
        if ch:
            parts.append({1: "mono", 2: "stereo", 6: "5.1", 8: "7.1"}.get(ch, f"{ch}ch"))
        audio_detail = " · ".join(parts) or "—"

    container = Path(path).suffix.lstrip(".").upper() or "—"

    bitrate_text = ""
    try:
        bps = int(fmt.get("bit_rate") or 0)
        if bps > 0:
            bitrate_text = f"{bps / 1_000_000:.1f} Mb/s" if bps >= 1_000_000 else f"{bps // 1000} kb/s"
    except (TypeError, ValueError):
        pass

    counts = []
    if v_streams:
        counts.append(f"{len(v_streams)}V")
    if a_streams:
        counts.append(f"{len(a_streams)}A")
    if s_streams:
        counts.append(f"{len(s_streams)}S")
    stream_text = " · ".join(counts) or "—"

    duration = "—"
    try:
        sec = float(fmt.get("duration") or 0)
        if sec > 0:
            duration = _format_duration(sec)
    except (TypeError, ValueError):
        pass

    return {
        "resolution": resolution,
        "codec": codec,
        "fps": fps or "—",
        "bitrate": bitrate_text or "—",
        "streams": stream_text,
        "duration": duration,
        "aspect": aspect,
        "container": container,
        "audio": audio_detail,
    }


class VideoMetaWorker(QThread):
    ready = Signal(str, dict)

    def __init__(self, paths: list[str], parent: QObject | None = None):
        super().__init__(parent)
        self._paths = list(paths)
        self._stop = threading.Event()

    def cancel(self) -> None:
        self._stop.set()
        try:
            self.requestInterruption()
        except RuntimeError:
            pass

    def run(self) -> None:  # noqa: N802
        for path in self._paths:
            if self._stop.is_set() or self.isInterruptionRequested():
                return
            meta = probe_video_meta(path)
            if not self._stop.is_set() and not self.isInterruptionRequested():
                self.ready.emit(path, meta)


def probe_audio_meta(path: str) -> dict[str, str]:
    """Read audio stream info and embedded tags via ffprobe."""
    import json

    empty = {"codec": "—", "bitrate": "—", "sample_rate": "—",
             "channels": "—", "duration": "—",
             "artist": "—", "album": "—", "title": "—", "year": "—"}
    try:
        from ..tool_paths import resolve_tool
    except Exception:
        return empty
    ffprobe = resolve_tool("ffprobe")
    if not ffprobe:
        return empty
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            [
                ffprobe, "-v", "error", "-print_format", "json",
                "-show_format", "-show_streams", path,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=6,
            creationflags=flags,
        )
        if proc.returncode != 0 or not proc.stdout:
            return empty
        data = json.loads(proc.stdout.decode("utf-8", errors="replace"))
    except (OSError, subprocess.SubprocessError, ValueError):
        return empty

    streams = data.get("streams") or []
    fmt = data.get("format") or {}
    a_streams = [s for s in streams if s.get("codec_type") == "audio"]
    tags = {str(k).lower(): str(v) for k, v in (fmt.get("tags") or {}).items()}
    for ast in a_streams:
        for k, v in (ast.get("tags") or {}).items():
            tags.setdefault(str(k).lower(), str(v))

    codec = "—"
    sample_rate = "—"
    channels = "—"
    bps = 0
    if a_streams:
        ast = a_streams[0]
        codec = str(ast.get("codec_name") or "").upper() or "—"
        try:
            sr = int(ast.get("sample_rate") or 0)
            if sr:
                sample_rate = f"{sr / 1000:g} kHz"
        except (TypeError, ValueError):
            pass
        try:
            ch = int(ast.get("channels") or 0)
            if ch:
                channels = {1: "mono", 2: "stereo", 6: "5.1", 8: "7.1"}.get(ch, f"{ch}ch")
        except (TypeError, ValueError):
            pass
        try:
            bps = int(ast.get("bit_rate") or 0)
        except (TypeError, ValueError):
            pass
    if not bps:
        try:
            bps = int(fmt.get("bit_rate") or 0)
        except (TypeError, ValueError):
            pass
    bitrate = (f"{bps // 1000} kb/s" if bps >= 1000 else "—") if bps else "—"

    duration = "—"
    try:
        sec = float(fmt.get("duration") or 0)
        if sec > 0:
            duration = _format_duration(sec)
    except (TypeError, ValueError):
        pass

    year_raw = tags.get("date") or tags.get("year") or ""
    year = year_raw[:4] if year_raw else "—"

    return {
        "codec": codec,
        "bitrate": bitrate,
        "sample_rate": sample_rate,
        "channels": channels,
        "duration": duration,
        "artist": tags.get("artist") or "—",
        "album": tags.get("album") or "—",
        "title": tags.get("title") or "—",
        "year": year,
    }


class AudioMetaWorker(QThread):
    ready = Signal(str, dict)

    def __init__(self, paths: list[str], parent: QObject | None = None):
        super().__init__(parent)
        self._paths = list(paths)
        self._stop = threading.Event()

    def cancel(self) -> None:
        self._stop.set()
        try:
            self.requestInterruption()
        except RuntimeError:
            pass

    def run(self) -> None:  # noqa: N802
        for path in self._paths:
            if self._stop.is_set() or self.isInterruptionRequested():
                return
            meta = probe_audio_meta(path)
            if not self._stop.is_set() and not self.isInterruptionRequested():
                self.ready.emit(path, meta)


def _page_size_label(width_pt: float, height_pt: float) -> str:
    w_in, h_in = width_pt / 72.0, height_pt / 72.0
    short, long = min(w_in, h_in), max(w_in, h_in)
    if abs(short - 8.27) < 0.25 and abs(long - 11.69) < 0.25:
        return "A4"
    if abs(short - 8.5) < 0.25 and abs(long - 11.0) < 0.25:
        return "Letter"
    if abs(short - 8.5) < 0.25 and abs(long - 14.0) < 0.25:
        return "Legal"
    if abs(short - 5.83) < 0.25 and abs(long - 8.27) < 0.25:
        return "A5"
    if abs(short - 11.69) < 0.25 and abs(long - 16.54) < 0.25:
        return "A3"
    return f"{w_in:.1f} × {h_in:.1f} in"


def probe_document_meta(path: str) -> dict[str, str]:
    """Read document type, page count/size, encryption, and PDF metadata."""
    suffix = Path(path).suffix.lstrip(".").upper() or "—"
    meta = {
        "type": suffix,
        "page_size": "—",
        "encrypted": "—",
        "title": "—",
        "author": "—",
        "subject": "—",
        "version": "—",
        "pages": "—",
    }
    if suffix != "PDF":
        if suffix in ("JPG", "JPEG", "PNG", "WEBP", "BMP", "TIF", "TIFF"):
            meta["pages"] = "1"
            meta["encrypted"] = "Open"
            try:
                from PIL import Image
                with Image.open(path) as img:
                    meta["page_size"] = f"{img.size[0]} × {img.size[1]}"
            except Exception:
                pass
        return meta

    try:
        from pypdf import PdfReader
        reader = PdfReader(path, strict=False)
        encrypted = bool(reader.is_encrypted)
        meta["encrypted"] = "Locked" if encrypted else "Open"
        hdr = str(getattr(reader, "pdf_header", "") or "")
        if hdr.startswith("%PDF-"):
            meta["version"] = hdr[5:].strip()
        if not encrypted:
            meta["pages"] = str(len(reader.pages))
            if len(reader.pages) > 0:
                box = reader.pages[0].mediabox
                meta["page_size"] = _page_size_label(float(box.width), float(box.height))
            info = reader.metadata
            if info:
                for key, field in (("title", "/Title"), ("author", "/Author"), ("subject", "/Subject")):
                    val = str(info.get(field) or "").strip()
                    if val:
                        meta[key] = val
    except Exception:
        pass
    return meta


class DocumentMetaWorker(QThread):
    ready = Signal(str, dict)

    def __init__(self, paths: list[str], parent: QObject | None = None):
        super().__init__(parent)
        self._paths = list(paths)
        self._stop = threading.Event()

    def cancel(self) -> None:
        self._stop.set()
        try:
            self.requestInterruption()
        except RuntimeError:
            pass

    def run(self) -> None:  # noqa: N802
        for path in self._paths:
            if self._stop.is_set() or self.isInterruptionRequested():
                return
            meta = probe_document_meta(path)
            if not self._stop.is_set() and not self.isInterruptionRequested():
                self.ready.emit(path, meta)
