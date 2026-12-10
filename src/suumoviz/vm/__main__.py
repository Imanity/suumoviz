from __future__ import annotations

import argparse
import json
import select
import socket
import sqlite3
import subprocess
import threading
from collections import OrderedDict
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from suumoviz.vm.api import CANCEL_CHECK, ROUTES
from suumoviz.vm.crawl import crawl
from suumoviz.vm.db import connect, get_meta, import_tokyo


def serve(database: Path, host: str, port: int):
    fast_queries = threading.BoundedSemaphore(2)
    history_queries = threading.BoundedSemaphore(1)
    cache, lock = OrderedDict(), threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            url = urlsplit(self.path)
            if url.path == "/api/health":
                self.send_json(200, b'{"status":"ok"}')
                return
            if url.path not in ROUTES:
                self.send_json(404, b'{"error":"not found"}')
                return
            if len(self.path) > 4096:
                self.send_json(400, b'{"error":"query too long"}')
                return
            semaphore = history_queries if url.path == "/api/history" else fast_queries
            if not semaphore.acquire(timeout=3):
                self.send_json(503, b'{"error":"busy; retry shortly"}')
                return
            con = None
            token = CANCEL_CHECK.set(self.disconnected)
            try:
                con = connect(database, readonly=True)
                con.execute("BEGIN")
                key = (get_meta(con, "revision"), self.path)
                with lock:
                    cached = cache.get(key)
                if cached is None:
                    params = {k: v[-1] for k, v in parse_qs(url.query, max_num_fields=30).items()}
                    payload = ROUTES[url.path](con, params)
                    cached = json.dumps(
                        payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")
                    ).encode()
                    with lock:
                        cache[key] = cached
                        while len(cache) > 24:
                            cache.popitem(last=False)
                self.send_json(200, cached)
            except ValueError as exc:
                self.send_json(400, json.dumps({"error": str(exc)}, ensure_ascii=False).encode())
            except sqlite3.OperationalError:
                self.send_json(
                    503, b'{"error":"query temporarily unavailable; narrow filters or retry"}'
                )
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                CANCEL_CHECK.reset(token)
                if con is not None:
                    con.close()
                semaphore.release()

        def disconnected(self):
            try:
                readable, _, _ = select.select([self.connection], [], [], 0)
                return bool(readable) and self.connection.recv(1, socket.MSG_PEEK) == b""
            except (OSError, ValueError):
                return True

        def send_json(self, status, body):
            with suppress(BrokenPipeError, ConnectionResetError):
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(body)

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    print(json.dumps({"serving": f"http://{host}:{port}", "database": str(database)}), flush=True)
    server.serve_forever()


def main():
    parser = argparse.ArgumentParser(description="SuumoViz VM application (independent of Pages)")
    parser.add_argument("--db", type=Path, default=Path("vm-data/suumoviz.sqlite"))
    sub = parser.add_subparsers(dest="command", required=True)
    importer = sub.add_parser("import-tokyo")
    importer.add_argument("--data-dir", type=Path, required=True)
    importer.add_argument("--commit", default="")
    sync = sub.add_parser("sync-tokyo")
    sync.add_argument("--repository", type=Path, required=True)
    daily = sub.add_parser("crawl")
    daily.add_argument("--prefectures", default="tokyo,kanagawa,saitama,chiba")
    daily.add_argument("--max-pages", type=int)
    api = sub.add_parser("serve")
    api.add_argument("--host", default="127.0.0.1")
    api.add_argument("--port", type=int, default=8766)
    args = parser.parse_args()
    if args.command == "import-tokyo":
        result = import_tokyo(args.db, args.data_dir, source_commit=args.commit)
    elif args.command == "sync-tokyo":
        repository = args.repository.resolve()
        if not (repository / ".git").exists():
            subprocess.run(
                [
                    "git",
                    "clone",
                    "--single-branch",
                    "--branch",
                    "data",
                    "--depth",
                    "1",
                    "https://github.com/Imanity/suumoviz.git",
                    str(repository),
                ],
                check=True,
            )
        else:
            subprocess.run(
                ["git", "-C", str(repository), "fetch", "--depth", "1", "origin", "data"],
                check=True,
            )
            # This checkout is dedicated to read-only synchronization, not a developer checkout.
            subprocess.run(
                ["git", "-C", str(repository), "checkout", "--detach", "FETCH_HEAD"], check=True
            )
        commit = subprocess.check_output(
            ["git", "-C", str(repository), "rev-parse", "HEAD"], text=True
        ).strip()
        result = import_tokyo(args.db, repository, source_commit=commit)
    elif args.command == "crawl":
        if args.max_pages is not None and args.max_pages < 1:
            parser.error("--max-pages must be positive")
        result = crawl(args.db, tuple(args.prefectures.split(",")), max_pages=args.max_pages)
    else:
        serve(args.db, args.host, args.port)
        return
    print(json.dumps(result, ensure_ascii=False), flush=True)
    if result.get("status") in ("blocked", "partial"):
        raise SystemExit(2 if result["status"] == "blocked" else 1)


if __name__ == "__main__":
    main()
