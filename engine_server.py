#!/usr/bin/env python3
"""
LocalSTTBridge inference engine server (runs inside WSL2 venv with faster-whisper).

Language is permanently fixed to Japanese ("ja").
"""

from __future__ import annotations

import argparse
import io
import json
import os
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from faster_whisper import WhisperModel

from wav_validator import make_silence_wav, validate_wav

FIXED_LANGUAGE = "ja"
DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent / "config.json"


def _parse_engine_host_port(engine_url: str) -> tuple[str, int]:
    parsed = urllib.parse.urlparse(engine_url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 8089
    return host, port


def load_engine_config(path: Path) -> dict[str, Any]:
    cfg: dict[str, Any] = {}
    if path.exists():
        with path.open("r", encoding="utf-8") as f:
            cfg = json.load(f)

    if os.environ.get("STT_MODEL"):
        cfg["model"] = os.environ["STT_MODEL"]
    if os.environ.get("STT_DEVICE"):
        cfg["device"] = os.environ["STT_DEVICE"]
    if os.environ.get("STT_COMPUTE_TYPE"):
        cfg["compute_type"] = os.environ["STT_COMPUTE_TYPE"]
    if os.environ.get("STT_ENGINE_URL"):
        cfg["engine_url"] = os.environ["STT_ENGINE_URL"]

    default_host, default_port = _parse_engine_host_port(
        str(cfg.get("engine_url", "http://127.0.0.1:8089"))
    )
    cfg["engine_host"] = os.environ.get("STT_ENGINE_HOST") or default_host
    if os.environ.get("STT_ENGINE_PORT"):
        cfg["engine_port"] = int(os.environ["STT_ENGINE_PORT"])
    else:
        cfg["engine_port"] = default_port
    return cfg


def make_engine_handler(
    model: WhisperModel,
    model_name: str,
    device: str,
    compute_type: str,
    beam_size: int,
    vad_filter: bool,
    transcribe_lock: threading.Lock,
):
    class EngineHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            sys_msg = format % args
            print(f"[stt-engine] {self.address_string()} - {sys_msg}", flush=True)

        def _send_json(self, code: int, obj: dict[str, Any]) -> None:
            raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != "/health":
                self._send_json(404, {"error": "not_found"})
                return
            self._send_json(
                200,
                {
                    "status": "ok",
                    "model": model_name,
                    "device": device,
                    "compute_type": compute_type,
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
                with transcribe_lock:
                    segments, _info = model.transcribe(
                        io.BytesIO(raw_body),
                        language=FIXED_LANGUAGE,
                        beam_size=beam_size,
                        vad_filter=vad_filter,
                    )
                    text = "".join(seg.text for seg in segments).strip()
            except Exception as exc:
                self.log_error("STT inference error: %s", exc)
                self._send_json(500, {"error": f"inference_error: {exc}"})
                return

            elapsed_ms = int((time.monotonic() - t0) * 1000)
            duration_sec = round(wav_info.duration_sec, 3)
            self.log_message(
                "transcribed duration_sec=%.3f elapsed_ms=%d chars=%d",
                duration_sec,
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
            )

    return EngineHandler


def main() -> None:
    parser = argparse.ArgumentParser(description="LocalSTTBridge faster-whisper engine server")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH, help="Path to config.json")
    parser.add_argument("--host", type=str, default=None, help="Bind host override")
    parser.add_argument("--port", type=int, default=None, help="Bind port override")
    parser.add_argument("--model", type=str, default=None, help="Whisper model size/path override")
    parser.add_argument("--device", type=str, default=None, help="Device override (cpu / cuda)")
    parser.add_argument("--compute-type", type=str, default=None, help="Compute type override (int8 / float16 / ...)")
    parser.add_argument("--no-warmup", action="store_true", help="Skip startup silence warmup")
    args = parser.parse_args()

    cfg = load_engine_config(args.config)
    host = args.host or str(cfg.get("engine_host", "127.0.0.1"))
    port = args.port or int(cfg.get("engine_port", 8089))
    model_name = args.model or str(cfg.get("model", "small"))
    device = args.device or str(cfg.get("device", "cpu"))
    compute_type = args.compute_type or str(cfg.get("compute_type", "int8"))
    beam_size = int(cfg.get("beam_size", 5))
    vad_filter = bool(cfg.get("vad_filter", True))
    warmup_on_start = bool(cfg.get("warmup_on_start", True)) and (not args.no_warmup)

    print(
        f"[stt-engine] loading WhisperModel(model={model_name}, device={device}, compute_type={compute_type}, language={FIXED_LANGUAGE})...",
        flush=True,
    )
    t_load = time.monotonic()
    model = WhisperModel(model_name, device=device, compute_type=compute_type)
    load_sec = time.monotonic() - t_load
    print(f"[stt-engine] model loaded in {load_sec:.2f}s", flush=True)

    if warmup_on_start:
        print("[stt-engine] running startup silence warmup...", flush=True)
        t_warm = time.monotonic()
        silence_wav = make_silence_wav(duration_sec=0.5, sample_rate=16000)
        segments, _ = model.transcribe(
            io.BytesIO(silence_wav),
            language=FIXED_LANGUAGE,
            beam_size=beam_size,
            vad_filter=False,
        )
        _ = list(segments)
        warm_sec = time.monotonic() - t_warm
        print(f"[stt-engine] warmup done in {warm_sec:.2f}s", flush=True)

    transcribe_lock = threading.Lock()
    httpd = ThreadingHTTPServer(
        (host, port),
        make_engine_handler(
            model=model,
            model_name=model_name,
            device=device,
            compute_type=compute_type,
            beam_size=beam_size,
            vad_filter=vad_filter,
            transcribe_lock=transcribe_lock,
        ),
    )
    print(f"[stt-engine] listening on http://{host}:{port}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n[stt-engine] shutting down", flush=True)
        httpd.server_close()


if __name__ == "__main__":
    main()
