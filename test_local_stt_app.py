#!/usr/bin/env python3
"""Unit tests for local_stt_app.py (uses only the Python standard library)."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from dataclasses import dataclass
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

from local_stt_app import (
    EngineState,
    load_app_config,
    make_native_handler,
    parse_args,
    resolve_ascii_model_dir,
)
from wav_validator import make_silence_wav


@dataclass
class _DummySegment:
    text: str


class _DummyWhisperModel:
    def __init__(self, text: str = "  こんにちは  ", should_fail: bool = False) -> None:
        self.text = text
        self.should_fail = should_fail
        self.last_language: str | None = None
        self.last_beam_size: int | None = None
        self.last_vad_filter: bool | None = None

    def transcribe(
        self,
        audio: Any,
        *,
        language: str,
        beam_size: int = 5,
        vad_filter: bool = True,
    ):
        self.last_language = language
        self.last_beam_size = beam_size
        self.last_vad_filter = vad_filter
        if self.should_fail:
            raise RuntimeError("mock inference failure")
        return [_DummySegment(self.text)], None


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


class NativeAppServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.state = EngineState(
            model_name="small",
            device="cpu",
            compute_type="int8",
            host="127.0.0.1",
            port=0,
            model_dir=Path(tempfile.gettempdir()) / "LocalSTTBridgeTestModels",
        )
        self.srv = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            make_native_handler(self.state, beam_size=5, vad_filter=True),
        )
        self.port = self.srv.server_address[1]
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.port}"

    def tearDown(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()

    def test_health_returns_503_while_downloading_and_warming_up(self) -> None:
        self.state.update(status="downloading", detail="DL中", download_progress=45)
        status, data = _http_request(f"{self.base_url}/health")
        self.assertEqual(status, 503)
        self.assertEqual(data["status"], "unavailable")
        self.assertEqual(data["state"], "downloading")
        self.assertEqual(data["download_progress"], 45)
        self.assertIn("45%", self.state.status_label_ja())

        self.state.update(status="warming_up", detail="ウォームアップ中", download_progress=None)
        status, data = _http_request(f"{self.base_url}/health")
        self.assertEqual(status, 503)
        self.assertEqual(data["state"], "warming_up")
        self.assertEqual(self.state.status_label_ja(), "ウォームアップ中...")

    def test_health_returns_200_when_ready(self) -> None:
        self.state.update(status="ready", model=_DummyWhisperModel())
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

    def test_stt_returns_503_before_ready(self) -> None:
        wav_bytes = make_silence_wav(duration_sec=1.0)
        status, data = _http_request(
            f"{self.base_url}/stt",
            method="POST",
            body=wav_bytes,
            headers={"Content-Type": "audio/wav"},
        )
        self.assertEqual(status, 503)
        self.assertEqual(data["error"], "engine_not_ready")

    def test_stt_success_fixes_language_ja(self) -> None:
        dummy = _DummyWhisperModel(text="  おはようございます  ")
        self.state.update(status="ready", model=dummy)
        wav_bytes = make_silence_wav(duration_sec=1.5)
        status, data = _http_request(
            f"{self.base_url}/stt",
            method="POST",
            body=wav_bytes,
            headers={"Content-Type": "audio/wav"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["text"], "おはようございます")
        self.assertEqual(data["language"], "ja")
        self.assertAlmostEqual(data["duration_sec"], 1.5, places=3)
        self.assertEqual(dummy.last_language, "ja")
        self.assertEqual(dummy.last_beam_size, 5)
        self.assertTrue(dummy.last_vad_filter)

    def test_stt_invalid_wav_returns_400(self) -> None:
        self.state.update(status="ready", model=_DummyWhisperModel())
        status, data = _http_request(
            f"{self.base_url}/stt",
            method="POST",
            body=b"not-a-wav",
            headers={"Content-Type": "audio/wav"},
        )
        self.assertEqual(status, 400)
        self.assertIn("invalid_wav", data["error"])

    def test_stt_inference_error_returns_500(self) -> None:
        self.state.update(status="ready", model=_DummyWhisperModel(should_fail=True))
        wav_bytes = make_silence_wav(duration_sec=1.0)
        status, data = _http_request(
            f"{self.base_url}/stt",
            method="POST",
            body=wav_bytes,
            headers={"Content-Type": "audio/wav"},
        )
        self.assertEqual(status, 500)
        self.assertIn("inference_error", data["error"])


class NativeAppConfigTests(unittest.TestCase):
    def test_parse_headless_args(self) -> None:
        args = parse_args(
            [
                "--headless",
                "--host",
                "127.0.0.1",
                "--port",
                "18081",
                "--model-dir",
                "C:\\LocalSTT\\models",
                "--no-warmup",
            ]
        )
        self.assertTrue(args.headless)
        self.assertEqual(args.host, "127.0.0.1")
        self.assertEqual(args.port, 18081)
        self.assertEqual(args.model_dir, "C:\\LocalSTT\\models")
        self.assertTrue(args.no_warmup)

    def test_resolve_ascii_model_dir_explicit(self) -> None:
        p = resolve_ascii_model_dir("C:\\CustomModels")
        self.assertEqual(p, Path("C:\\CustomModels"))

    def test_load_app_config_env_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = Path(tmpdir) / "config.json"
            cfg_path.write_text(json.dumps({"port": 8081, "model": "small"}), encoding="utf-8")
            old_dir = os.environ.get("STT_MODEL_DIR")
            try:
                os.environ["STT_MODEL_DIR"] = "C:\\ProgramData\\LocalSTTBridge\\models"
                cfg = load_app_config(cfg_path)
                self.assertEqual(cfg["model_dir"], "C:\\ProgramData\\LocalSTTBridge\\models")
            finally:
                if old_dir is None:
                    os.environ.pop("STT_MODEL_DIR", None)
                else:
                    os.environ["STT_MODEL_DIR"] = old_dir


if __name__ == "__main__":
    unittest.main()
