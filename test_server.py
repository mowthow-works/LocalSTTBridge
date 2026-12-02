#!/usr/bin/env python3
"""Unit tests for LocalSTTBridge (uses only the Python standard library)."""

from __future__ import annotations

import io
import json
import os
import struct
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from server import load_config, make_handler
from wav_validator import make_silence_wav, validate_wav


def _make_mock_engine(
    *,
    health_ok: bool = True,
    stt_text: str = "  こんにちは  ",
    stt_status: int = 200,
):
    state: dict[str, Any] = {
        "health_ok": health_ok,
        "stt_text": stt_text,
        "stt_status": stt_status,
        "last_wav_bytes": 0,
    }

    class MockEngineHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            pass

        def _send_json(self, code: int, obj: dict[str, Any]) -> None:
            raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if self.path != "/health":
                self._send_json(404, {"error": "not_found"})
                return
            if not state["health_ok"]:
                self._send_json(503, {"status": "loading"})
                return
            self._send_json(
                200,
                {
                    "status": "ok",
                    "model": "small",
                    "device": "cpu",
                    "compute_type": "int8",
                },
            )

        def do_POST(self) -> None:
            if self.path != "/stt":
                self._send_json(404, {"error": "not_found"})
                return
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            state["last_wav_bytes"] = len(raw)
            if state["stt_status"] != 200:
                self._send_json(state["stt_status"], {"error": "mock_engine_failure"})
                return
            wav_info = validate_wav(raw)
            self._send_json(
                200,
                {
                    "text": state["stt_text"],
                    "language": "ja",
                    "duration_sec": round(wav_info.duration_sec, 3),
                },
            )

    srv = ThreadingHTTPServer(("127.0.0.1", 0), MockEngineHandler)
    return srv, state


def _http_request(
    url: str,
    *,
    method: str = "GET",
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    req = urllib.request.Request(url, data=body, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


class WavValidatorTests(unittest.TestCase):
    def test_valid_16khz_mono_wav(self) -> None:
        wav_bytes = make_silence_wav(duration_sec=1.5, sample_rate=16000)
        info = validate_wav(wav_bytes)
        self.assertEqual(info.sample_rate, 16000)
        self.assertEqual(info.channels, 1)
        self.assertEqual(info.sample_width, 2)
        self.assertEqual(info.num_frames, 24000)
        self.assertAlmostEqual(info.duration_sec, 1.5, places=3)

    def test_valid_60_sec_wav_accepted(self) -> None:
        wav_bytes = make_silence_wav(duration_sec=60.0, sample_rate=16000)
        info = validate_wav(wav_bytes)
        self.assertAlmostEqual(info.duration_sec, 60.0, places=3)

    def test_empty_or_non_wav_raises(self) -> None:
        with self.assertRaises(ValueError):
            validate_wav(b"")
        with self.assertRaises(ValueError):
            validate_wav(b"not a wav file at all" * 5)

    def test_truncated_wav_raises(self) -> None:
        wav_bytes = make_silence_wav(duration_sec=0.5)
        with self.assertRaises(ValueError):
            validate_wav(wav_bytes[:44])

    def test_zero_frames_wav_raises(self) -> None:
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(b"")
        with self.assertRaises(ValueError):
            validate_wav(buf.getvalue())

    def test_corrupt_riff_size_raises(self) -> None:
        bad = b"RIFF" + struct.pack("<I", 100) + b"WAVEfmt " + b"\x00" * 40
        with self.assertRaises(ValueError):
            validate_wav(bad)


class BridgeServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine_srv, self.engine_state = _make_mock_engine()
        self.engine_port = self.engine_srv.server_address[1]
        self.engine_thread = threading.Thread(
            target=self.engine_srv.serve_forever, daemon=True
        )
        self.engine_thread.start()

        cfg = {
            "host": "127.0.0.1",
            "port": 0,
            "engine_url": f"http://127.0.0.1:{self.engine_port}",
            "model": "small",
            "device": "cpu",
            "compute_type": "int8",
            "request_timeout_sec": 15,
        }
        self.bridge_srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(cfg))
        self.bridge_port = self.bridge_srv.server_address[1]
        self.bridge_thread = threading.Thread(
            target=self.bridge_srv.serve_forever, daemon=True
        )
        self.bridge_thread.start()
        self.base_url = f"http://127.0.0.1:{self.bridge_port}"

    def tearDown(self) -> None:
        self.bridge_srv.shutdown()
        self.bridge_srv.server_close()
        self.engine_srv.shutdown()
        self.engine_srv.server_close()

    def test_health_ok(self) -> None:
        status, data = _http_request(f"{self.base_url}/health")
        self.assertEqual(status, 200)
        self.assertEqual(
            data,
            {
                "status": "ok",
                "model": "small",
                "device": "cpu",
                "compute_type": "int8",
            },
        )

    def test_health_unavailable_when_engine_not_ready(self) -> None:
        self.engine_state["health_ok"] = False
        status, data = _http_request(f"{self.base_url}/health")
        self.assertEqual(status, 503)
        self.assertEqual(data["status"], "unavailable")

    def test_health_unavailable_when_engine_stopped(self) -> None:
        self.engine_srv.shutdown()
        status, data = _http_request(f"{self.base_url}/health")
        self.assertEqual(status, 503)
        self.assertEqual(data["status"], "unavailable")

    def test_stt_success_strips_whitespace_and_fixes_ja(self) -> None:
        wav_bytes = make_silence_wav(duration_sec=2.0)
        status, data = _http_request(
            f"{self.base_url}/stt",
            method="POST",
            body=wav_bytes,
            headers={"Content-Type": "audio/wav"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["text"], "こんにちは")
        self.assertEqual(data["language"], "ja")
        self.assertAlmostEqual(data["duration_sec"], 2.0, places=3)
        self.assertEqual(self.engine_state["last_wav_bytes"], len(wav_bytes))

    def test_stt_empty_text_on_silence(self) -> None:
        self.engine_state["stt_text"] = "   "
        wav_bytes = make_silence_wav(duration_sec=1.0)
        status, data = _http_request(
            f"{self.base_url}/stt",
            method="POST",
            body=wav_bytes,
            headers={"Content-Type": "audio/wav"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["text"], "")
        self.assertEqual(data["language"], "ja")

    def test_stt_accepts_60_sec_wav(self) -> None:
        self.engine_state["stt_text"] = "テスト発話"
        wav_bytes = make_silence_wav(duration_sec=60.0)
        status, data = _http_request(
            f"{self.base_url}/stt",
            method="POST",
            body=wav_bytes,
            headers={"Content-Type": "audio/wav"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["text"], "テスト発話")
        self.assertAlmostEqual(data["duration_sec"], 60.0, places=3)

    def test_stt_invalid_wav_returns_400(self) -> None:
        status, data = _http_request(
            f"{self.base_url}/stt",
            method="POST",
            body=b"invalid wav payload",
            headers={"Content-Type": "audio/wav"},
        )
        self.assertEqual(status, 400)
        self.assertIn("invalid_wav", data["error"])

    def test_stt_empty_body_returns_400(self) -> None:
        status, data = _http_request(
            f"{self.base_url}/stt",
            method="POST",
            body=b"",
            headers={"Content-Type": "audio/wav"},
        )
        self.assertEqual(status, 400)
        self.assertEqual(data["error"], "empty_body")

    def test_stt_engine_500_returns_500(self) -> None:
        self.engine_state["stt_status"] = 500
        wav_bytes = make_silence_wav(duration_sec=1.0)
        status, data = _http_request(
            f"{self.base_url}/stt",
            method="POST",
            body=wav_bytes,
            headers={"Content-Type": "audio/wav"},
        )
        self.assertEqual(status, 500)
        self.assertIn("error", data)

    def test_unknown_path_returns_404(self) -> None:
        status, data = _http_request(f"{self.base_url}/unknown")
        self.assertEqual(status, 404)
        self.assertEqual(data["error"], "not_found")


class ConfigOverrideTests(unittest.TestCase):
    def test_env_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = Path(tmpdir) / "config.json"
            cfg_path.write_text(
                json.dumps(
                    {
                        "host": "0.0.0.0",
                        "port": 8081,
                        "model": "small",
                        "device": "cpu",
                        "compute_type": "int8",
                        "request_timeout_sec": 60,
                    }
                ),
                encoding="utf-8",
            )
            old_env = {
                k: os.environ.get(k)
                for k in (
                    "STT_PORT",
                    "STT_MODEL",
                    "STT_DEVICE",
                    "STT_COMPUTE_TYPE",
                    "STT_TIMEOUT_SEC",
                )
            }
            try:
                os.environ["STT_PORT"] = "9091"
                os.environ["STT_MODEL"] = "medium"
                os.environ["STT_DEVICE"] = "cuda"
                os.environ["STT_COMPUTE_TYPE"] = "float16"
                os.environ["STT_TIMEOUT_SEC"] = "30"
                cfg = load_config(cfg_path)
                self.assertEqual(cfg["port"], 9091)
                self.assertEqual(cfg["model"], "medium")
                self.assertEqual(cfg["device"], "cuda")
                self.assertEqual(cfg["compute_type"], "float16")
                self.assertEqual(cfg["request_timeout_sec"], 30.0)
            finally:
                for k, v in old_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v


if __name__ == "__main__":
    unittest.main()
