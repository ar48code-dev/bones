#!/usr/bin/env python3
"""Write or check docs/skeleton.json, the proof that both apps stand on one skeleton (see bones/skeleton.py).

    python3 scripts/render_skeleton.py --write     # regenerate from the code
    python3 scripts/render_skeleton.py --check     # exit 1 if the committed file differs from what the code gives now
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from bones.skeleton import SkeletonError, build_report   # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", action="store_true")
    mode.add_argument("--check", action="store_true")
    parser.add_argument("--repo", default=os.path.dirname(HERE))
    args = parser.parse_args(argv)
    path = os.path.join(args.repo, "docs", "skeleton.json")
    try:
        report = build_report(args.repo)
    except SkeletonError as exc:
        print(f"cannot build the report: {exc}", file=sys.stderr)
        return 2
    if args.write:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(report, handle, indent=2)
            handle.write("\n")
        print(f"wrote docs/skeleton.json: {len(report['apps'])} apps, {len(report['shared'])} shared bones modules")
        return 0
    try:
        with open(path, encoding="utf-8") as handle:
            same = json.load(handle) == report
    except (OSError, ValueError):
        same = False
    if not same:
        print("docs/skeleton.json is stale or missing: run `python3 scripts/render_skeleton.py --write`", file=sys.stderr)
        return 1
    print("docs/skeleton.json is current")
    return 0


if __name__ == "__main__":
    sys.exit(main())
