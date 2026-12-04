"""O1 (A7): the messy Downloads folder that ORBIT's hosted sandbox starts from. Deterministic from a seed: the same seed gives the same names,
bytes, modes and modification times. Small by design (well inside the sandbox caps) and awkward on purpose: mixed types, an upper-case extension,
duplicates, hidden files, odd and hostile names (markup, spaces, a leading dash, non-ASCII), a FILE named like a folder the organizer would create
("Documents"), nested folders, and links that stay inside the folder. Standard library only; uses nothing from the rest of ORBIT."""
from __future__ import annotations

import os
import random
import secrets
from collections.abc import Callable

MAX_FILES = 500
MAX_BYTES = 20 * 1024 * 1024
BASE_TIME = 1_767_225_600            # 2026-01-01T00:00:00Z: fixed, so the same seed gives the same modification times
MONTH_SECONDS = 30 * 24 * 3600
SPAN_MONTHS = 8

_TOP = (
    "holiday-{n}.jpg", "IMG_{n:04d}.JPG", "Screenshot {n}.png", "photo-{n}.jpeg", "invoice_{n}.pdf", "notes-{n}.txt", "report-{n}.docx", "budget-{n}.csv",
    "backup-{n}.zip", "song-{n}.mp3", "script-{n}.py", "data-{n}.json", "installer-{n}.exe", "slides-{n}.pptx", "clip-{n}.mp4", "archive-{n}.tar.gz",
)
_FIXED = (
    "resume.pdf", "holiday-1.jpg", "holiday-1 (1).jpg", "report.docx", "report copy.docx", "Meeting notes.txt", "Meeting notes (1).txt", ".DS_Store", ".hidden_note",
    "-rf.txt", "<b>bold.txt", "<img src=x onerror=alert(1)>.txt", "weird  name   with spaces.pdf", "\u00fcn\u00efcode-\u30d5\u30a1\u30a4\u30eb.txt",
    '"quoted" name.txt', "UPPER.PNG", "README", "no_extension_file", "taxes 2025.pdf", "Documents",
)
_COPIES = {"holiday-1 (1).jpg": "holiday-1.jpg", "report copy.docx": "report.docx", "Meeting notes (1).txt": "Meeting notes.txt"}   # same bytes as the original
_NESTED = (
    "old stuff/2019/taxes.pdf", "old stuff/2019/photo.jpg", "old stuff/readme.txt", "projects/site/index.html", "projects/site/style.css",
    "projects/site/app.js", "from phone/IMG_0001.jpg", "from phone/IMG_0002.jpg", "from phone/video.mp4",
)
_LINKS = (("shortcut to projects", "projects"), ("latest", "old stuff/2019/taxes.pdf"), ("resume-link.pdf", "resume.pdf"))


def _check(root: str, seed: object) -> None:
    if not os.path.isdir(root):
        raise ValueError("the sandbox folder does not exist")
    if os.listdir(root):
        raise ValueError("the sandbox folder is not empty; nothing was written")
    if seed is not None and (type(seed) is not int or not 0 <= seed < 2**63):
        raise ValueError("the seed must be a whole number from 0 to 2**63 - 1")


def make_messy_folder(root: str, seed: int | None = None, *, pick_seed: Callable[[], int] = lambda: secrets.randbelow(2**31)) -> dict[str, int]:
    """Fill the EMPTY folder `root`. Returns {"seed", "files", "bytes"} (regular files only)."""
    _check(root, seed)
    seed = pick_seed() if seed is None else seed
    rng = random.Random(seed)
    names: list[str] = list(_FIXED) + list(_NESTED)
    for pattern in _TOP:
        for _ in range(rng.randint(1, 3)):
            names.append(pattern.format(n=rng.randint(1, 9999)))
    seen: set[str] = set()
    files = total = 0
    bodies: dict[str, bytes] = {}
    for rel in names:
        if rel in seen:
            continue
        seen.add(rel)
        path = os.path.join(root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        size = rng.randint(20, 1800)
        original = _COPIES.get(rel)
        data = bodies[original] if original else _body(rng, size)
        bodies[rel] = data
        if files + 1 > MAX_FILES or total + len(data) > MAX_BYTES:
            break
        with open(path, "wb") as handle:
            handle.write(data)
        os.chmod(path, rng.choice((0o644, 0o644, 0o644, 0o600, 0o664)))
        stamp = BASE_TIME + rng.randint(0, SPAN_MONTHS * MONTH_SECONDS)
        os.utime(path, (stamp, stamp))
        files += 1
        total += len(data)
    for link, target in _LINKS:
        if os.path.lexists(os.path.join(root, link)) or not os.path.lexists(os.path.join(root, target)):
            continue
        path = os.path.join(root, link)
        os.symlink(target if "/" not in link else os.path.relpath(target, os.path.dirname(link)), path)
        stamp = BASE_TIME + rng.randint(0, SPAN_MONTHS * MONTH_SECONDS)
        os.utime(path, (stamp, stamp), follow_symlinks=False)
    return {"seed": seed, "files": files, "bytes": total}


def _body(rng: random.Random, size: int) -> bytes:
    return bytes(rng.getrandbits(8) for _ in range(size))
