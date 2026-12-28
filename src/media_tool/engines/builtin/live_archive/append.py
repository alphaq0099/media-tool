"""Append settled files to the active Live Archive.

The watcher's archives accumulate like ``LiveArchive.ps1``: one archive grows
until it reaches the size limit, then the next name takes over. Appending is
done on a copy, verified, and only then atomically swapped into place, so a
failed append never damages the archive that is already there.

ZIP/CBZ use :mod:`zipfile` in append mode and keep the existing compressed
entries byte-for-byte. 7z and encrypted archives use the 7-Zip adapter, which
can append to both formats without recompressing the old members.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import stat
import tempfile
import uuid
import zipfile
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from ....jobs import checkpoint
from ....zip_archive import CHUNK, zip_time

# A 7-Zip listing is bounded; these are ordinary live archives, not datasets.
MAX_LIST_BYTES = 64 * 1024**2
_VALIDATED_ZIPS: dict[str, tuple[int, int]] = {}


def _key(path: Path) -> str:
    return os.path.normcase(os.path.abspath(os.fspath(path)))


def _regular(source: Path):
    """Return lstat for an ordinary file, or raise a clear error."""
    try:
        info = source.lstat()
    except OSError as error:
        raise ValueError(f"The source disappeared before it was archived: {source.name}") from error
    if (not stat.S_ISREG(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & 0x400):
        raise ValueError(f"Only ordinary files can be archived: {source.name}")
    return info


def _unique(name: str, used: set[str]) -> str:
    """A free entry name, keeping the extension for readability."""
    if name.casefold() not in used:
        return name
    stem, suffix = os.path.splitext(name)
    counter = 2
    while True:
        candidate = f"{stem} ({counter}){suffix}"
        if candidate.casefold() not in used:
            return candidate
        counter += 1


def _password(settings: Mapping[str, Any]) -> str | None:
    if not settings.get("archive_encrypt"):
        return None
    handle = str(settings.get("password") or "")
    if not handle:
        return None
    from ....private_values import resolve

    try:
        return resolve(handle)
    except ValueError as error:
        raise ValueError(
            "Re-enter the archive password: the saved value is no longer in memory."
        ) from error


def _free_space(destination: Path, needed: int) -> None:
    try:
        free = shutil.disk_usage(destination).free
    except OSError:
        return
    if free < needed:
        raise OSError(
            "Not enough free space to append safely; free some space and retry.")


def _validate_existing_zip(path: Path) -> None:
    """CRC-check an existing ZIP once per process and content version."""
    try:
        info = path.stat()
    except OSError:
        return
    signature = (int(info.st_size), int(info.st_mtime_ns))
    if _VALIDATED_ZIPS.get(_key(path)) == signature:
        return
    with zipfile.ZipFile(path, "r") as archive:
        bad = archive.testzip()
    if bad:
        raise ValueError(
            f"The existing archive is damaged at {bad!r}; move it aside before watching.")
    _VALIDATED_ZIPS[_key(path)] = signature


def _check_unchanged(source: Path, before) -> None:
    after = _regular(source)
    if (after.st_size, after.st_mtime_ns) != (before.st_size, before.st_mtime_ns):
        raise ValueError(f"The source changed while it was being archived: {source.name}")


# --------------------------------------------------------------------------- zip


def _append_zip(sources: Sequence[Path], settings: Mapping[str, Any],
                target: Path, temp: Path,
                cancelled: Callable[[], bool],
                progress: Callable[[int, int, str], None]) -> None:
    level = int(settings.get("archive_level", 0) or 0)
    method = zipfile.ZIP_STORED if level == 0 else zipfile.ZIP_DEFLATED
    existing = target.is_file()
    if existing:
        _validate_existing_zip(target)
        shutil.copyfile(target, temp)
        with zipfile.ZipFile(target, "r") as archive:
            before = [(info.filename, info.file_size, info.CRC,
                       info.date_time, info.compress_type, info.external_attr)
                      for info in archive.infolist()]
        used = {name.casefold() for name, *_ in before}
    else:
        before, used = [], set()
    planned: list[tuple[str, int, str]] = []
    total = sum(_regular(source).st_size for source in sources)
    done = 0
    with zipfile.ZipFile(temp, "a" if existing else "w", compression=method,
                         compresslevel=level or None, allowZip64=True) as archive:
        for source in sources:
            checkpoint(cancelled)
            info = _regular(source)
            name = _unique(source.name, used)
            used.add(name.casefold())
            item = zipfile.ZipInfo(name, zip_time(info.st_mtime_ns))
            item.create_system = 3
            item.external_attr = (stat.S_IFREG | 0o644) << 16
            item.compress_type = method
            item.compress_level = level or None
            item.file_size = info.st_size
            digest = hashlib.sha256()
            with source.open("rb") as stream, archive.open(
                    item, "w", force_zip64=info.st_size >= zipfile.ZIP64_LIMIT) as out:
                while chunk := stream.read(CHUNK):
                    checkpoint(cancelled)
                    out.write(chunk)
                    digest.update(chunk)
                    done += len(chunk)
                    progress(done, total, source.name)
            _check_unchanged(source, info)
            planned.append((name, info.st_size, digest.hexdigest()))

    with zipfile.ZipFile(temp, "r") as archive:
        infos = archive.infolist()
        current = [(info.filename, info.file_size, info.CRC,
                    info.date_time, info.compress_type, info.external_attr)
                   for info in infos]
        if current[:len(before)] != before:
            raise ValueError("Existing archive entries changed while appending.")
        added = infos[len(before):]
        if [info.filename for info in added] != [name for name, _, _ in planned]:
            raise ValueError("The appended entries are not the planned files.")
        for info, (name, size, expected) in zip(added, planned):
            digest = hashlib.sha256()
            with archive.open(info) as stream:
                while chunk := stream.read(CHUNK):
                    checkpoint(cancelled)
                    digest.update(chunk)
            if info.file_size != size or digest.hexdigest() != expected:
                raise ValueError(f"Appended file failed verification: {name}")


# --------------------------------------------------------------------------- 7z


def _switches(password: str | None) -> list[str]:
    return ["-p"] if password is not None else []


def _listing(path: Path, password: str | None,
             cancelled: Callable[[], bool]) -> list[dict[str, str]]:
    from ....seven_archive import seven_run

    output = seven_run(["l", "-slt", "-ba", "-sccUTF-8", *_switches(password),
                        "--", str(path)], password, cancelled,
                       max_bytes=MAX_LIST_BYTES)
    if len(output) > MAX_LIST_BYTES:
        raise ValueError("The archive listing is too large to verify.")
    rows: list[dict[str, str]] = []
    for block in output.decode("utf-8-sig").replace("\r\n", "\n").strip().split("\n\n"):
        fields = dict(line.split(" = ", 1) for line in block.splitlines() if " = " in line)
        if "Path" in fields:
            rows.append(fields)
    return rows


def _files(rows: Sequence[Mapping[str, str]]) -> dict[str, tuple[int, str]]:
    files = {}
    for fields in rows:
        folder = (fields.get("Folder") == "+"
                  or fields.get("Attributes", "").startswith("D"))
        if folder:
            continue
        name = str(fields["Path"]).replace("\\", "/").rstrip("/")
        files[name] = (int(fields.get("Size") or 0), str(fields.get("CRC") or ""))
    return files


def _hash_entry(path: Path, name: str, password: str | None,
                cancelled: Callable[[], bool]) -> str:
    from ....seven_archive import seven_run

    digest = hashlib.sha256()
    seven_run(["x", "-so", "-bso0", "-bsp0", *_switches(password), "--",
               str(path), name], password, cancelled, digest.update)
    return digest.hexdigest()


def _append_seven(sources: Sequence[Path], settings: Mapping[str, Any],
                  target: Path, temp: Path,
                  cancelled: Callable[[], bool],
                  progress: Callable[[int, int, str], None]) -> None:
    from ....seven_archive import seven_run

    fmt = str(settings.get("archive_format") or "zip").casefold()
    level = int(settings.get("archive_level", 0) or 0)
    password = _password(settings)
    encrypt_names = (password is not None and fmt == "7z"
                     and bool(settings.get("archive_encrypt_names", True)))
    existing = target.is_file()
    before: dict[str, tuple[int, str]] = {}
    if existing:
        shutil.copyfile(target, temp)
        before = _files(_listing(target, password, cancelled))
    used = {name.casefold() for name in before}
    stage = Path(tempfile.mkdtemp(prefix=".live-append-", dir=target.parent))
    planned: list[tuple[str, int, str]] = []
    total = sum(_regular(source).st_size for source in sources)
    done = 0
    try:
        for source in sources:
            checkpoint(cancelled)
            info = _regular(source)
            name = _unique(source.name, used)
            used.add(name.casefold())
            copy = stage / name
            digest = hashlib.sha256()
            with source.open("rb") as stream, copy.open("xb") as out:
                while chunk := stream.read(CHUNK):
                    checkpoint(cancelled)
                    out.write(chunk)
                    digest.update(chunk)
                    done += len(chunk)
                    progress(done, total, source.name)
            _check_unchanged(source, info)
            shutil.copystat(source, copy)
            planned.append((name, info.st_size, digest.hexdigest()))
        args = ["a", "-t" + fmt, "-mx=" + str(level), "-mmt=2",
                "-bso0", "-bsp0", "-y"]
        if fmt == "7z":
            args.extend(["-ms=off", "-md=16m"] if level else ["-m0=Copy"])
        if password is not None:
            args.append("-p")
            args.extend(["-mhe=" + ("on" if encrypt_names else "off")]
                        if fmt == "7z" else ["-mem=AES256"])
        seven_run([*args, "--", str(temp),
                   *[f"./{name}" for name, _, _ in planned]],
                  password, cancelled, cwd=stage)
    finally:
        shutil.rmtree(stage, ignore_errors=True)

    current = _files(_listing(temp, password, cancelled))
    expected_names = set(before) | {name for name, _, _ in planned}
    if set(current) != expected_names:
        raise ValueError("Archive entries do not match the planned set after appending.")
    for name, (size, crc) in before.items():
        if current.get(name) != (size, crc):
            raise ValueError("Existing archive entries changed while appending.")
    for name, size, expected in planned:
        if name not in current or current[name][0] != size:
            raise ValueError(f"The appended file is missing from the archive: {name}")
        if _hash_entry(temp, name, password, cancelled) != expected:
            raise ValueError(f"Appended file failed verification: {name}")
    if password is not None:
        rows = _listing(temp, password, cancelled)
        fields_by_name = {
            str(fields["Path"]).replace("\\", "/").rstrip("/"): fields
            for fields in rows if "Path" in fields
        }
        for name, size, _expected in planned:
            fields = fields_by_name.get(name, {})
            if size and fields.get("Encrypted") != "+":
                raise ValueError(f"The appended file is not encrypted: {name}")
            if size and "AES" not in fields.get("Method", ""):
                raise ValueError(f"The appended file does not use AES: {name}")
    from ....seven_archive import seven_run as run

    run(["t", "-bso0", "-bsp0", *_switches(password), "--", str(temp)],
        password, cancelled)
    if encrypt_names:
        try:
            run(["l", "-slt", "-ba", "--", str(temp)], None, cancelled)
        except ValueError:
            pass
        else:
            raise ValueError("Archive filenames are readable without a password.")


# --------------------------------------------------------------------------- api


def append_archive(sources: Sequence[Path], settings: Mapping[str, Any],
                   temp_dir: Path, cancelled: Callable[[], bool],
                   progress: Callable[[int, int, str], None],
                   *, name: str) -> tuple[Path, int]:
    """Append the batch to ``name`` and return the verified archive and size."""
    destination = Path(str(settings.get("destination") or ""))
    if not destination.is_dir():
        raise ValueError(f"The destination folder is missing: {destination}")
    if (not name or "/" in name or "\\" in name or name in (".", "..")
            or Path(name).is_absolute()):
        raise ValueError(f"Invalid archive name: {name}")
    from ....planning import validate_name

    name_error = validate_name(name)
    if name_error:
        raise ValueError(f"Invalid archive name: {name_error}")
    target = destination / name
    if target.resolve().parent != destination.resolve():
        raise ValueError(f"Archive path escapes destination folder: {name}")
    if target.exists() and not target.is_file():
        raise ValueError(f"The archive name is already occupied: {target.name}")
    batch = tuple(Path(source) for source in sources)
    if not batch:
        raise ValueError("No settled files to archive.")
    sizes = sum(_regular(source).st_size for source in batch)
    old_size = target.stat().st_size if target.is_file() else 0
    _free_space(destination, old_size + 2 * sizes + 16 * 1024**2)
    temp = destination / f".{name}.{uuid.uuid4().hex}.part"
    fmt = str(settings.get("archive_format") or "zip").casefold()
    encrypted = (bool(settings.get("archive_encrypt"))
                 and bool(settings.get("password")))
    try:
        if fmt in ("zip", "cbz") and not encrypted:
            _append_zip(batch, settings, target, temp, cancelled, progress)
        else:
            _append_seven(batch, settings, target, temp, cancelled, progress)
        if not temp.is_file():
            raise ValueError("The archive was not written.")
        os.replace(temp, target)
        try:
            size = target.stat().st_size
        except OSError:
            size = 0
        _VALIDATED_ZIPS.pop(_key(target), None)
        return target, size
    finally:
        try:
            if temp.exists():
                temp.unlink()
        except OSError:
            pass
