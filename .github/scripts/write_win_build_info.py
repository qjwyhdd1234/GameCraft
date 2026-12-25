"""Run from a clean GameCraft git checkout. Output stays outside backend/gas."""
from __future__ import annotations

import argparse
import datetime
import json
from pathlib import Path
import subprocess


def git(*args: str) -> str:
    return subprocess.check_output(["git", *args], text=True, encoding="utf-8").strip()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--expected-sha")
    args = parser.parse_args()
    if args.output.name != "build_info.json" or args.output.resolve().is_relative_to(Path("backend").resolve()):
        raise SystemExit("Write build_info.json to an isolated staging directory.")
    sha = git("rev-parse", "--verify", "HEAD")
    if args.expected_sha and args.expected_sha.strip().lower() != sha:
        raise SystemExit("Checkout differs from expected Git commit")
    if git("status", "--porcelain=v1", "--untracked-files=normal"):
        raise SystemExit("Use a clean checkout for a release candidate")
    version = json.loads(Path("version.json").read_text(encoding="utf-8"))["version"]
    info = dict(buildSha=sha, buildDirty=False, version=version,
                builtAt=datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"))
    args.output.parent.mkdir(exist_ok=True, parents=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(info, stream, ensure_ascii=False)
    print(sha)


if __name__ == "__main__":
    main()
