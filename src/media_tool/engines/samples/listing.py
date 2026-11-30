"""A second example engine: write a small JSON inventory beside each file.

It shows the same bridge with a required text setting, a number field and a
choice, and it demonstrates that planning must decide targets before run.
"""
import json
import os
import sys
import time

SETTINGS = {}


def emit(message):
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()


def issues(*messages):
    emit({"type": "issues", "issues": [
        {"message": text, "severity": "error"} for text in messages]})


def target_for(source, settings):
    extension = settings.get("extension") or ".listing.json"
    if not extension.startswith("."):
        extension = "." + extension
    return source + extension


def plan(message):
    settings = dict(SETTINGS)
    settings.update(message.get("settings") or {})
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
            problems.append({"message": f"{os.path.basename(target)} already exists.",
                             "severity": "warning", "path": target})
            continue
        items.append({
            "source": source,
            "target": target,
            "size": int(entry.get("size") or 0),
            "note": "inventory",
            "data": {"extension": settings.get("extension")},
        })
    emit({
        "type": "planned",
        "items": items,
        "issues": problems,
        "summary": f"{len(items)} inventor{'ies' if len(items) != 1 else 'y'}",
        "estimated_bytes": sum(item["size"] for item in items),
    })


def run(message):
    item = message.get("item") or {}
    settings = dict(SETTINGS)
    settings.update(message.get("settings") or {})
    source = item.get("source", "")
    target = item.get("target") or target_for(source, settings)
    if not source or not os.path.isfile(source):
        issues(f"Not a file: {source}")
        return
    try:
        info = os.stat(source)
        with open(source, "rb") as stream:
            head = stream.read(int(settings.get("head_bytes", 16)))
        payload = {
            "name": os.path.basename(source),
            "size": info.st_size,
            "modified": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(info.st_mtime)),
            "head_hex": head.hex(),
        }
        text = json.dumps(payload, indent=2 if bool(settings.get("pretty", True)) else None)
        os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
        temporary = target + ".part"
        with open(temporary, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text + "\n")
        os.replace(temporary, target)
    except OSError as error:
        issues(str(error))
        return
    emit({"type": "progress", "done": 1, "total": 1})
    emit({"type": "result", "ok": True, "target": target,
          "bytes_written": os.path.getsize(target), "message": "Wrote an inventory."})


def main():
    global SETTINGS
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
