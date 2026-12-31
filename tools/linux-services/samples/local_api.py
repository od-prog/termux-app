#!/usr/bin/env python3
"""Disposable loopback-only HTTP API backed by a caller-supplied SQLite file."""
import json
import os
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

DB = os.environ["CZ_G4_DB"]

class Handler(BaseHTTPRequestHandler):
    def respond(self, status, payload):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if urlparse(self.path).path == "/health":
            self.respond(200, {"status": "ok"})
        elif urlparse(self.path).path == "/items":
            with sqlite3.connect(DB) as db:
                rows = db.execute("SELECT value FROM items ORDER BY id").fetchall()
            self.respond(200, {"items": [row[0] for row in rows]})
        else:
            self.respond(404, {"error": "not found"})

    def do_POST(self):
        if urlparse(self.path).path != "/items":
            return self.respond(404, {"error": "not found"})
        length = int(self.headers.get("Content-Length", "0"))
        if length < 1 or length > 4096:
            return self.respond(400, {"error": "invalid body size"})
        try:
            value = json.loads(self.rfile.read(length))["value"]
            if not isinstance(value, str) or not value or len(value) > 200:
                raise ValueError("invalid value")
        except (ValueError, KeyError, json.JSONDecodeError):
            return self.respond(400, {"error": "invalid payload"})
        with sqlite3.connect(DB) as db:
            db.execute("INSERT INTO items(value) VALUES (?)", (value,))
        self.respond(201, {"stored": value})

    def log_message(self, *_):
        pass

if __name__ == "__main__":
    with ThreadingHTTPServer(("127.0.0.1", int(os.environ.get("CZ_G4_PORT", "0"))), Handler) as server:
        print(server.server_port, flush=True)
        server.serve_forever()
