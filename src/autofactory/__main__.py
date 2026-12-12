"""CLI: serve | worker | submit | status."""

from __future__ import annotations

import argparse
import json
import sys
import time

from . import logsetup
from .config import Settings
from .db import Database
from .models import IdeaIn
from .pipeline import Coordinator
from .worker import Worker


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="autofactory")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve", help="API + UI + in-process workers (http://127.0.0.1:8765)")
    sub.add_parser("worker", help="run workers only, no web server")
    s = sub.add_parser("submit", help="submit an idea directly (no server needed)")
    s.add_argument("--idea", required=True)
    s.add_argument("--problem", default="")
    s.add_argument("--solution", default="")
    s.add_argument("--title")
    sub.add_parser("status", help="print projects and job states")
    sub.add_parser("backup", help="take a verified online backup of the database")
    r = sub.add_parser("restore", help="restore a backup (stop the server first)")
    r.add_argument("file")
    r.add_argument("--force", action="store_true")
    sub.add_parser("health", help="print health and integrity")
    args = ap.parse_args(argv)

    settings = Settings.from_env()
    logsetup.setup(settings)

    if args.cmd == "serve":
        import uvicorn

        from .api import create_app

        print(f"Control centre: http://{settings.host}:{settings.port}/  (data dir: {settings.home})")
        uvicorn.run(create_app(settings), host=settings.host, port=settings.port, log_level="warning")
        return 0

    if args.cmd == "restore":
        from pathlib import Path

        from . import ops

        ops.restore(Path(args.file), settings.db_path, args.force)
        print("restored and verified")
        return 0
    db = Database(settings.db_path)
    coord = Coordinator(db, settings)
    if args.cmd == "backup":
        from . import ops

        print(ops.backup(db, settings))
        return 0
    if args.cmd == "health":
        from . import ops

        print(json.dumps(ops.health(db, settings), indent=2))
        return 0
    if args.cmd == "worker":
        w = Worker(db, settings, coord)
        w.start()
        print("worker running; Ctrl+C to stop")
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            w.stop()
        return 0
    if args.cmd == "submit":
        p = coord.submit_idea(IdeaIn(idea=args.idea, problem=args.problem, solution=args.solution, title=args.title))
        print(json.dumps({"id": p["id"], "status": p["status"]}))
        return 0
    if args.cmd == "status":
        for p in coord.list_projects():
            full = coord.get_project(p["id"])
            stages = ", ".join(f"{s['name']}={s['display_status']}" for s in full["stages"] if s["built"])
            print(f"{p['id']}  {p['status']:<20} {p['title'][:40]:<40} {stages}")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
