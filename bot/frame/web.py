"""Static file server for the slideshow, bound to 127.0.0.1 only.

Stdlib http.server with three tweaks: no per-request logging (keeps journald
quiet), no dotfiles or directory listings, and no caching of the JSON files.

    python -m frame.web --root ~/frame/www --port 8080
"""

from __future__ import annotations

import argparse
import functools
import logging
import sys
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

log = logging.getLogger("frame.web")


class Handler(SimpleHTTPRequestHandler):
    server_version = "frame"
    sys_version = ""

    def _blocked(self) -> bool:
        path = unquote(urlsplit(self.path).path)
        return any(part.startswith(".") for part in path.split("/") if part)

    def send_head(self):
        if self._blocked():
            self.send_error(HTTPStatus.NOT_FOUND)
            return None
        return super().send_head()

    def list_directory(self, path):  # no directory listings
        self.send_error(HTTPStatus.NOT_FOUND)
        return None

    def end_headers(self):
        path = urlsplit(self.path).path
        if path.endswith((".json", ".html")) or path.endswith("/"):
            self.send_header("Cache-Control", "no-store")
        elif path.startswith("/photos/"):
            self.send_header("Cache-Control", "max-age=86400")  # photo names never change
        super().end_headers()

    def log_message(self, fmt, *args):
        pass

    def log_error(self, fmt, *args):
        if args and str(args[0]).startswith("404"):
            return  # a missing photo is routine (e.g. just undone)
        log.warning("%s - %s", self.address_string(), fmt % args)


def make_server(root: Path, host: str = "127.0.0.1", port: int = 8080) -> ThreadingHTTPServer:
    handler = functools.partial(Handler, directory=str(root))
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    return server


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, stream=sys.stdout, format="%(levelname)s %(name)s: %(message)s")
    p = argparse.ArgumentParser(prog="python -m frame.web")
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8080)
    args = p.parse_args(argv)
    if args.host not in ("127.0.0.1", "localhost", "::1"):
        p.error("refusing to listen on anything but localhost")
    server = make_server(args.root, args.host, args.port)
    log.info("serving %s on http://%s:%d/", args.root, args.host, args.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
