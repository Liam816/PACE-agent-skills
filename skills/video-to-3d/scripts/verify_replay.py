#!/usr/bin/env python3
"""Snapshot or verify explicit replay inputs. Keep the manifest outside renderer outputs."""
import argparse
import hashlib
import json
from pathlib import Path
import sys


def fingerprint(root, name):
    rel = Path(name)
    if rel.anchor or ".." in rel.parts or not rel.parts:
        raise ValueError("expected a project-relative file: " + name)
    path = (root / rel).resolve(strict=True)
    path.relative_to(root)  # Reject symlinks escaping the project.
    if not path.is_file():
        raise ValueError("not a regular file: " + name)
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
            size += len(block)
    return {"bytes": size, "sha256": digest.hexdigest()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    for action in ("snapshot", "check"):
        cmd = actions.add_parser(action)
        cmd.add_argument("--root", type=Path, required=True)
        cmd.add_argument("--manifest", type=Path, required=True)
        if action == "snapshot":
            cmd.add_argument("files", nargs="+", type=Path)
    args = parser.parse_args()
    root = args.root.resolve(strict=True)
    if args.action == "snapshot":
        files = {p.as_posix(): fingerprint(root, p.as_posix()) for p in args.files}
        args.manifest.parent.mkdir(parents=True, exist_ok=True)
        with args.manifest.open("x", encoding="utf-8") as out:
            json.dump({"version": 1, "files": files}, out, sort_keys=True, indent=2)
            out.write("\n")
    else:
        data = json.loads(args.manifest.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("version") != 1:
            raise ValueError("invalid or unsupported manifest")
        files = data.get("files")
        if not isinstance(files, dict) or not files:
            raise ValueError("missing or empty file list")
        errors = []
        for name, expected in files.items():
            try:
                if fingerprint(root, name) != expected:
                    errors.append("changed: " + name)
            except (OSError, ValueError, RuntimeError) as exc:
                errors.append(f"{name}: {exc}")
        if errors:
            raise ValueError("\n".join(errors))
    print(f"{args.action} OK ({len(files)} files)")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError) as err:
        sys.exit(str(err))
