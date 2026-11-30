"""T2 race test (R2): a thread swaps a real directory for a symlink to the outside while the main thread resolves.

The invariant is not "always accepted" or "always rejected". It is: whenever a path is accepted, the object it
resolved to is the one inside the scope (identity check), never the outside file; and the only exception that may
come out is Rejected. Counts are reported in the assertion message so a vacuous run is visible."""
import os
import sys
import threading
import time

import pytest

from bones.errors import Rejected
from bones.scope import Scope, kernel_mode_available

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux-only guarantee")
MODES = [
    "fdwalk",
    pytest.param("kernel", marks=pytest.mark.skipif(not kernel_mode_available(), reason="openat2 is not available on this kernel or sandbox")),
]
DURATION_SECONDS = 1.5


def ident(path):
    st = os.stat(path)
    return (st.st_dev, st.st_ino)


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("target", ["d/secret.txt", "d/sub/secret.txt", "d/missing.txt"])
def test_directory_swapped_for_symlink_never_leaks_the_outside(tmp_path, mode, target):
    root, outside = tmp_path / "tree", tmp_path / "outside"
    (root / "d" / "sub").mkdir(parents=True)
    (root / "d" / "secret.txt").write_text("inside")
    (root / "d" / "sub" / "secret.txt").write_text("inside")
    (outside / "sub").mkdir(parents=True)
    (outside / "secret.txt").write_text("outside")
    (outside / "sub" / "secret.txt").write_text("outside")
    os.symlink("../outside", root / "stage")  # relative link that leaves the scope

    inside_ids = {ident(root / "d"), ident(root / "d" / "secret.txt"), ident(root / "d" / "sub" / "secret.txt"), ident(root / "d" / "sub"), ident(root)}
    outside_ids = {ident(outside), ident(outside / "secret.txt"), ident(outside / "sub"), ident(outside / "sub" / "secret.txt")}
    assert not inside_ids & outside_ids

    stop = threading.Event()
    swaps = [0]
    swapper_error: list[BaseException] = []

    def swapper():
        try:
            while not stop.is_set():
                os.rename(root / "d", root / "hold")        # the real folder steps aside
                os.rename(root / "stage", root / "d")       # the name "d" is now a symlink to the outside
                os.rename(root / "d", root / "stage")       # and back
                os.rename(root / "hold", root / "d")        # the real folder returns
                swaps[0] += 1
        except BaseException as exc:  # pragma: no cover - reported below
            swapper_error.append(exc)

    thread = threading.Thread(target=swapper, daemon=True)
    accepted = rejected = 0
    leaked: list[object] = []
    scope = Scope(root, mode=mode)
    thread.start()
    try:
        deadline = time.monotonic() + DURATION_SECONDS
        while time.monotonic() < deadline:
            try:
                resolved = scope.resolve(target)
            except Rejected as exc:
                assert exc.rule
                rejected += 1
                continue
            accepted += 1
            if resolved.identity in outside_ids or ".." in resolved.parts or resolved.rel.startswith("/"):
                leaked.append(resolved)
    finally:
        stop.set()
        thread.join(timeout=10)
        scope.close()
    assert not swapper_error, swapper_error
    assert not thread.is_alive()
    assert swaps[0] > 0, "the swapper never ran, so this test proved nothing"
    assert accepted + rejected > 0
    assert leaked == [], f"{len(leaked)} resolutions reached the outside (accepted={accepted}, rejected={rejected}, swaps={swaps[0]})"
    print(f"[race {mode} {target}] accepted={accepted} rejected={rejected} swaps={swaps[0]}")
    assert (root / "d" / "secret.txt").read_text() == "inside" and (outside / "secret.txt").read_text() == "outside"
