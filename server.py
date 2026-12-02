#!/usr/bin/env python3
"""
LocalSTTBridge: Local Japanese-fixed STT HTTP bridge server (Windows host side).

Uses only the Python standard library and forwards WAV audio to the WSL2
faster-whisper engine server.

Endpoints:
  - GET  /health : returns 200 JSON once the engine is loaded and ready
  - POST /stt    : accepts PCM WAV body (audio/wav) and returns {"text", "language": "ja", "duration_sec"}
"""

from __future__ import annotations

import argparse
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from wav_validator import validate_wav

FIXED_LANGUAGE = "ja"
DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent / "config.json"


def load_config(path: Path) -> dict[str, Any]:
    cfg: dict[str, Any] = {}
    if path.exists():
        with path.open("r", encoding="utf-8") as f:
            cfg = json.load(f)

    if os.environ.get("STT_HOST"):
        cfg["host"] = os.environ["STT_HOST"]
    if os.environ.get("STT_PORT"):
        cfg["port"] = int(os.environ["STT_PORT"])
    if os.environ.get("STT_ENGINE_URL"):
        cfg["engine_url"] = os.environ["STT_ENGINE_URL"].rstrip("/")
    if os.environ.get("STT_MODEL"):
        cfg["model"] = os.environ["STT_MODEL"]
    if os.environ.get("STT_DEVICE"):
        cfg["device"] = os.environ["STT_DEVICE"]
    if os.environ.get("STT_COMPUTE_TYPE"):
        cfg["compute_type"] = os.environ["STT_COMPUTE_TYPE"]
    if os.environ.get("STT_TIMEOUT_SEC"):
        cfg["request_timeout_sec"] = float(os.environ["STT_TIMEOUT_SEC"])
    return cfg


def make_handler(cfg: dict[str, Any]):
    engine_url = str(cfg.get("engine_url", "http://127.0.0.1:8089")).rstrip("/")
    request_timeout = float(cfg.get("request_timeout_sec", 60))

    class STTHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            sys_msg = format % args
            print(f"[stt-bridge] {self.address_string()} - {sys_msg}", flush=True)

        def _send_json(
            self,
            code: int,
            obj: dict[str, Any],
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != "/health":
                self._send_json(404, {"error": "not_found"})
                return

            try:
                req = urllib.request.Request(
                    f"{engine_url}/health",
                    headers={"User-Agent": "LocalSTTBridge/1.0"},
                )
                with urllib.request.urlopen(req, timeout=3) as resp:
                    if resp.status != 200:
                        self._send_json(
                            503,
                            {"status": "unavailable", "error": f"engine HTTP {resp.status}"},
                        )
                        return
                    engine_health = json.loads(resp.read().decode("utf-8"))
            except Exception as exc:
                self._send_json(503, {"status": "unavailable", "error": str(exc)})
                return

            if engine_health.get("status") != "ok":
                self._send_json(
                    503,
                    {"status": "unavailable", "error": "engine_not_ready", "detail": engine_health},
                )
                return

            self._send_json(
                200,
                {
                    "status": "ok",
                    "model": engine_health.get("model", cfg.get("model", "small")),
                    "device": engine_health.get("device", cfg.get("device", "cpu")),
                    "compute_type": engine_health.get("compute_type", cfg.get("compute_type", "int8")),
                },
            )

        def do_POST(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != "/stt":
                self._send_json(404, {"error": "not_found"})
                return

            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self._send_json(400, {"error": "invalid_content_length"})
                return

            if length <= 0:
                self._send_json(400, {"error": "empty_body"})
                return

            raw_body = self.rfile.read(length)
            try:
                wav_info = validate_wav(raw_body)
            except ValueError as exc:
                self._send_json(400, {"error": f"invalid_wav: {exc}"})
                return

            t0 = time.monotonic()
            try:
                req = urllib.request.Request(
                    f"{engine_url}/stt",
                    data=raw_body,
                    headers={
                        "Content-Type": "audio/wav",
                        "User-Agent": "LocalSTTBridge/1.0",
                    },
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=request_timeout) as resp:
                    engine_res = json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                err_body = exc.read().decode("utf-8", errors="replace")
                if exc.code == 400:
                    try:
                        err_obj = json.loads(err_body)
                    except json.JSONDecodeError:
                        err_obj = {"error": err_body or "bad_request"}
                    self._send_json(400, err_obj)
                else:
                    self.log_error("STT engine HTTP %s: %s", exc.code, err_body)
                    self._send_json(500, {"error": f"engine HTTP {exc.code}: {err_body}"})
                return
            except Exception as exc:
                self.log_error("STT engine error: %s", exc)
                self._send_json(500, {"error": str(exc)})
                return

            elapsed_ms = int((time.monotonic() - t0) * 1000)
            text = str(engine_res.get("text", "")).strip()
            duration_sec = engine_res.get("duration_sec", round(wav_info.duration_sec, 3))
            self.log_message(
                "STT ok duration_sec=%.3f elapsed_ms=%d chars=%d",
                float(duration_sec),
                elapsed_ms,
                len(text),
            )
            self._send_json(
                200,
                {
                    "text": text,
                    "language": FIXED_LANGUAGE,
                    "duration_sec": duration_sec,
                },
                extra_headers={"X-STT-Elapsed-Ms": str(elapsed_ms)},
            )

    return STTHandler


def main() -> None:
    parser = argparse.ArgumentParser(description="LocalSTTBridge: local Japanese-fixed STT HTTP bridge")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH, help="Path to config.json")
    parser.add_argument("--host", type=str, default=None, help="Bind host override")
    parser.add_argument("--port", type=int, default=None, help="Bind port override")
    parser.add_argument("--engine-url", type=str, default=None, help="Engine server URL override")
    parser.add_argument("--model", type=str, default=None, help="Reported model override")
    parser.add_argument("--device", type=str, default=None, help="Reported device override")
    parser.add_argument("--compute-type", type=str, default=None, help="Reported compute_type override")
    args = parser.parse_args()

    cfg = load_config(args.config)
    if args.host:
        cfg["host"] = args.host
    if args.port:
        cfg["port"] = args.port
    if args.engine_url:
        cfg["engine_url"] = args.engine_url.rstrip("/")
    if args.model:
        cfg["model"] = args.model
    if args.device:
        cfg["device"] = args.device
    if args.compute_type:
        cfg["compute_type"] = args.compute_type

    host = str(cfg.get("host", "0.0.0.0"))
    port = int(cfg.get("port", 8081))
    httpd = ThreadingHTTPServer((host, port), make_handler(cfg))
    print(
        f"[stt-bridge] listening on http://{host}:{port} "
        f"(engine={cfg.get('engine_url')}, model={cfg.get('model')}, "
        f"device={cfg.get('device')}, compute_type={cfg.get('compute_type')}, language={FIXED_LANGUAGE})",
        flush=True,
    )
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n[stt-bridge] shutting down", flush=True)
        httpd.server_close()


if __name__ == "__main__":
    main()
