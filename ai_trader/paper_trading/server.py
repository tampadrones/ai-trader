"""Minimal read-only operational status server for the paper runtime."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import argparse
import json

from .engine import PaperTradingEngine


def serve(state_path: str, host: str, port: int, mode: str) -> None:
    engine = PaperTradingEngine(state_path, mode=mode)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            if self.path not in ("/health", "/status"):
                self.send_error(404)
                return
            body = json.dumps(engine.status(), sort_keys=True).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            return

    ThreadingHTTPServer((host, port), Handler).serve_forever()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--state", default="state/paper_trader/paper.db")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8090)
    parser.add_argument("--mode", choices=["PAPER", "REPLAY"], default="PAPER")
    args = parser.parse_args()
    serve(args.state, args.host, args.port, args.mode)
