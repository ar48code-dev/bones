#!/usr/bin/env python3
"""Behind the on-save test hook: which test files belong to the file that was just saved?
Reads the hook payload (JSON) on stdin, finds every string that names a `bones/<module>.py` file, and prints the test files that go with it, one
per line: `tests/unit/test_<module>*.py` and `tests/properties/*<module>*.py`. Prints nothing (and still exits 0) when the payload is not JSON,
names no such file, or the module has no test named after it. The payload's field names are not documented, so every string anywhere in it is
looked at. Paths are normalised and must stay inside `<repo>/bones/`. Standard library only."""
import glob
import json
import os
import sys
def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from strings(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from strings(v)
def pick(payload_text, root):
    try:
        data = json.loads(payload_text)
    except (ValueError, TypeError):
        return []
    root = os.path.realpath(root)
    package = os.path.join(root, "bones")
    stems = set()
    for text in strings(data):
        if not text.endswith(".py") or "\0" in text:
            continue
        full = os.path.normpath(text if os.path.isabs(text) else os.path.join(root, text))
        if os.path.dirname(full) != package:
            continue
        stem = os.path.basename(full)[:-3]
        if stem and not stem.startswith("_"):
            stems.add(stem)
    found = set()
    for stem in stems:
        found.update(glob.glob(os.path.join(root, "tests", "unit", f"test_{glob.escape(stem)}*.py")))
        found.update(glob.glob(os.path.join(root, "tests", "properties", f"*{glob.escape(stem)}*.py")))
    return sorted(os.path.relpath(f, root).replace(os.sep, "/") for f in found)
def main():
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    try:
        text = sys.stdin.buffer.read().decode("utf-8", "replace")
    except OSError:
        text = ""
    for path in pick(text, root):
        print(path)
    return 0
if __name__ == "__main__":
    sys.exit(main())
