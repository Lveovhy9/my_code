# -*- coding: utf-8 -*-
"""
Tiny local HTTP receiver for alarm event upload tests.
"""

from __future__ import annotations

import argparse
import html
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse


def parse_args():
    parser = argparse.ArgumentParser(description="Local alarm event receiver.")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host")
    parser.add_argument("--port", type=int, default=8765, help="Bind port")
    parser.add_argument("--output", default="local_alarm_events.jsonl", help="JSONL file for received events")
    return parser.parse_args()


def load_recent_events(path: Path, limit: int = 50) -> list[dict]:
    if not path.exists():
        return []

    lines = path.read_text(encoding="utf-8").splitlines()[-limit:]
    events = []
    for line in lines:
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return events


def make_handler(output_path: Path):
    class AlarmHandler(BaseHTTPRequestHandler):
        server_version = "LocalAlarmCloud/1.0"

        def log_message(self, fmt: str, *args) -> None:
            print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {fmt % args}", flush=True)

        def send_json(self, status: int, payload: dict) -> None:
            body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path == "/health":
                self.send_json(200, {"ok": True})
                return

            if path != "/":
                self.send_json(404, {"ok": False, "error": "not found"})
                return

            events = load_recent_events(output_path)
            rows = []
            for event in reversed(events):
                event_time = event.get("event_time_text") or event.get("event_time_local") or ""
                alarm_channels = event.get("alarm_channels") or []
                freqs = ", ".join(
                    str(int(channel.get("frequency_hz") or 0))
                    for channel in alarm_channels
                )
                rows.append(
                    "<tr>"
                    f"<td>{html.escape(str(event_time))}</td>"
                    f"<td>{html.escape(str(event.get('site_id', '')))}</td>"
                    f"<td>{html.escape(str(event.get('device_id', '')))}</td>"
                    f"<td>{html.escape(freqs)}</td>"
                    f"<td><pre>{html.escape(json.dumps(event, ensure_ascii=False, indent=2))}</pre></td>"
                    "</tr>"
                )

            body_text = f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <title>Local Alarm Cloud</title>
  <meta http-equiv="refresh" content="5">
  <style>
    body {{ font-family: "Microsoft YaHei UI", sans-serif; margin: 24px; background: #f8fafc; color: #111827; }}
    h1 {{ margin: 0 0 8px; font-size: 24px; }}
    p {{ margin: 0 0 18px; color: #475569; }}
    table {{ width: 100%; border-collapse: collapse; background: white; }}
    th, td {{ border: 1px solid #e5e7eb; padding: 10px; vertical-align: top; text-align: left; }}
    th {{ background: #0f172a; color: white; }}
    pre {{ max-width: 760px; max-height: 300px; overflow: auto; margin: 0; font-size: 12px; }}
  </style>
</head>
<body>
  <h1>Local Alarm Cloud</h1>
  <p>POST endpoint: <code>/alarm</code>. Saved file: <code>{html.escape(str(output_path))}</code>. This page refreshes every 5 seconds.</p>
  <table>
    <thead>
      <tr><th>Time</th><th>Site</th><th>Device</th><th>Alarm Freqs Hz</th><th>Payload</th></tr>
    </thead>
    <tbody>
      {''.join(rows) if rows else '<tr><td colspan="5">No alarm events yet.</td></tr>'}
    </tbody>
  </table>
</body>
</html>"""
            body = body_text.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            if path != "/alarm":
                self.send_json(404, {"ok": False, "error": "not found"})
                return

            try:
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length)
                payload = json.loads(raw.decode("utf-8"))
            except Exception as exc:
                self.send_json(400, {"ok": False, "error": str(exc)})
                return

            output_path.parent.mkdir(parents=True, exist_ok=True)
            with output_path.open("a", encoding="utf-8") as file:
                file.write(json.dumps(payload, ensure_ascii=False) + "\n")

            alarm_freqs = [
                channel.get("frequency_hz")
                for channel in payload.get("alarm_channels", [])
            ]
            print(
                "Received alarm: "
                f"time={payload.get('event_time_text') or payload.get('event_time_local')} "
                f"freqs={alarm_freqs} "
                f"iq={payload.get('iq_file')}",
                flush=True,
            )
            self.send_json(200, {"ok": True, "saved_to": str(output_path)})

    return AlarmHandler


def main() -> None:
    args = parse_args()
    output_path = Path(args.output)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(output_path))
    print(f"Local alarm cloud listening: http://{args.host}:{args.port}/", flush=True)
    print(f"Alarm POST endpoint: http://{args.host}:{args.port}/alarm", flush=True)
    print(f"Saving events to: {output_path.resolve()}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("Local alarm cloud stopped.", flush=True)
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
