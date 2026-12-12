"""Deterministic command-line interface."""
import argparse
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

from circuitcity import __version__
from circuitcity.storage.snapshots import snapshot
from circuitcity.storage.workspace import init_workspace, load_manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="circuitcity")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init", help="Create a new native KiCad workspace")
    init.add_argument("path", type=Path)
    init.add_argument("--name")
    init.add_argument("--knowledge-root", type=Path)
    info = sub.add_parser("info", help="Read the versioned workspace manifest")
    info.add_argument("path", type=Path)
    snap = sub.add_parser("snapshot", help="Commit saved native changes to local Git")
    snap.add_argument("path", type=Path)
    snap.add_argument("-m", "--message", required=True)
    serve = sub.add_parser("serve", help="Serve the local health API")
    serve.add_argument("--port", type=int, default=8765)
    args = parser.parse_args(argv)
    try:
        if args.command == "init":
            result = init_workspace(args.path, args.name, args.knowledge_root)
            print(result.model_dump_json(indent=2))
        elif args.command == "info":
            print(load_manifest(args.path).model_dump_json(indent=2))
        elif args.command == "snapshot":
            load_manifest(args.path)
            print(json.dumps({"commit": snapshot(args.path, args.message)}))
        elif args.command == "serve":
            import uvicorn
            uvicorn.run("circuitcity.api.app:app", host="127.0.0.1", port=args.port)
    except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError) as exc:
        detail = exc.stderr.strip() if isinstance(exc, subprocess.CalledProcessError) and exc.stderr else str(exc)
        print(f"circuitcity: {detail}", file=sys.stderr)
        return 1
    return 0
