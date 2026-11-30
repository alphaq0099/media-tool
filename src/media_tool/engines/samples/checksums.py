"""A small batch engine for the JSON Lines bridge.

Plan writes nothing. Run creates one checksum sidecar per input next to the
source, through a temporary file, so a failed run never leaves a truncated
result. This file is intentionally standalone: copy it as the starting point for
a new script engine.
"""
import hashlib
import json
import os
import sys

SETTINGS = {}
SECRETS = {}


def emit(message):
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()


def issues(*messages):
    emit({"type": "issues", "issues": [
        {"message": text, "severity": "error"} for text in messages]})


def target_for(source, settings):
    algorithm = settings.get("algorithm", "sha256")
    suffix = settings.get("suffix", "")
    return source + (suffix or f".{algorithm}")


def plan(message):
    settings = dict(SETTINGS)
    settings.update(message.get("settings") or {})
    algorithm = settings.get("algorithm", "sha256")
    if algorithm not in ("sha256", "sha1", "md5"):
        issues("Choose sha256, sha1 or md5.")
        return
    overwrite = bool(settings.get("overwrite", False))
    items = []
    problems = []
    for entry in message.get("inputs") or []:
        source = entry.get("path", "")
        if not source or not os.path.isfile(source):
            problems.append({"message": f"Not a file: {source}", "severity": "error",
                             "path": source})
            continue
        target = target_for(source, settings)
        if os.path.exists(target) and not overwrite:
            problems.append({"message": f"{os.path.basename(target)} already exists; "
                                        "allow overwriting to replace it.",
                             "severity": "warning", "path": target})
            continue
        items.append({
            "source": source,
            "target": target,
            "size": int(entry.get("size") or 0),
            "note": algorithm.upper(),
            "data": {"algorithm": algorithm},
        })
    emit({
        "type": "planned",
        "items": items,
        "issues": problems,
        "summary": f"{len(items)} checksum{'s' if len(items) != 1 else ''}",
        "estimated_bytes": sum(item["size"] for item in items),
    })


def run(message):
    item = message.get("item") or {}
    settings = dict(SETTINGS)
    settings.update(message.get("settings") or {})
    algorithm = settings.get("algorithm") or (item.get("data") or {}).get("algorithm", "sha256")
    source = item.get("source", "")
    target = item.get("target") or target_for(source, settings)
    if not source or not os.path.isfile(source):
        issues(f"Not a file: {source}")
        return
    if os.path.exists(target) and not bool(settings.get("overwrite", False)):
        issues(f"{os.path.basename(target)} already exists.")
        return

    digest = hashlib.new(algorithm)
    total = os.path.getsize(source)
    done = 0
    try:
        with open(source, "rb") as stream:
            while True:
                chunk = stream.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
                done += len(chunk)
                emit({"type": "progress", "done": done, "total": max(total, done)})
        text = digest.hexdigest()
        if bool(settings.get("uppercase", False)):
            text = text.upper()
        os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
        temporary = target + ".part"
        with open(temporary, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(f"{text}  {os.path.basename(source)}\n")
        os.replace(temporary, target)
    except OSError as error:
        issues(str(error))
        return
    emit({"type": "result", "ok": True, "target": target, "bytes_written": os.path.getsize(target),
          "message": f"Wrote {algorithm.upper()} checksum."})


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            issues("The host sent a line that is not JSON.")
            return
        kind = message.get("type")
        if kind == "config":
            SETTINGS = dict(message.get("settings") or {})
        elif kind == "secret":
            SECRETS[str(message.get("name", ""))] = message.get("value", "")
        elif kind == "validate":
            emit({"type": "issues", "issues": []})
        elif kind == "plan":
            plan(message)
        elif kind == "run":
            run(message)
        elif kind == "stop":
            return


if __name__ == "__main__":
    main()
