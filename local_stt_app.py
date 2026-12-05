#!/usr/bin/env python3
"""
LocalSTTBridge Windows native single-process application.

Integrates the HTTP bridge and faster-whisper inference engine into a single
process (language permanently fixed to Japanese "ja").

Modes:
  - Tray resident mode (default): no console window, system tray icon showing
    status (downloading model / warming up / ready / error) and menu actions.
  - Headless mode (--headless): no tray icon, designed for child-process
    management by Desktop Mascot for Muse or CLI usage.
"""

from __future__ import annotations

import argparse
import io
import json
import logging
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

from wav_validator import make_silence_wav, validate_wav

FIXED_LANGUAGE = "ja"
APP_NAME = "LocalSTTBridge"
APP_VERSION = "0.2.0"


def get_app_dir() -> Path:
    """Return the directory containing the executable (frozen) or script."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _is_ascii(text: str) -> bool:
    try:
        text.encode("ascii")
        return True
    except UnicodeEncodeError:
        return False


def resolve_ascii_model_dir(configured: str | None = None) -> Path:
    """
    Resolve an ASCII-only directory path for CTranslate2 / faster-whisper models.

    CTranslate2 on Windows can fail to load models from paths containing
    non-ASCII characters (e.g. Japanese Windows usernames). When no explicit
    model_dir is configured, prefer an ASCII path such as
    C:\\ProgramData\\LocalSTTBridge\\models.
    """
    if configured:
        p = Path(configured).expanduser()
        return p

    candidates: list[Path] = []
    program_data = os.environ.get("ProgramData")
    if program_data and _is_ascii(program_data):
        candidates.append(Path(program_data) / APP_NAME / "models")

    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data and _is_ascii(local_app_data):
        candidates.append(Path(local_app_data) / APP_NAME / "models")

    sys_drive = os.environ.get("SystemDrive", "C:")
    if _is_ascii(sys_drive):
        candidates.append(Path(f"{sys_drive}\\") / APP_NAME / "models")

    # Fallback for non-Windows test environments
    candidates.append(Path.home() / ".cache" / APP_NAME / "models")

    for cand in candidates:
        try:
            cand.mkdir(parents=True, exist_ok=True)
            probe = cand / ".write_test"
            probe.write_text("ok", encoding="ascii")
            probe.unlink(missing_ok=True)
            return cand
        except OSError:
            continue

    # Last resort: return first candidate even if creation failed now
    return candidates[0]


def load_app_config(path: Path) -> dict[str, Any]:
    """Load config.json with environment variable overrides."""
    cfg: dict[str, Any] = {
        "host": "0.0.0.0",
        "port": 8081,
        "model": "small",
        "device": "cpu",
        "compute_type": "int8",
        "warmup_on_start": True,
        "beam_size": 5,
        "vad_filter": True,
        "model_dir": "",
    }
    if path.exists():
        with path.open("r", encoding="utf-8") as f:
            loaded = json.load(f)
            if isinstance(loaded, dict):
                cfg.update(loaded)

    if os.environ.get("STT_HOST"):
        cfg["host"] = os.environ["STT_HOST"]
    if os.environ.get("STT_PORT"):
        cfg["port"] = int(os.environ["STT_PORT"])
    if os.environ.get("STT_MODEL"):
        cfg["model"] = os.environ["STT_MODEL"]
    if os.environ.get("STT_DEVICE"):
        cfg["device"] = os.environ["STT_DEVICE"]
    if os.environ.get("STT_COMPUTE_TYPE"):
        cfg["compute_type"] = os.environ["STT_COMPUTE_TYPE"]
    if os.environ.get("STT_MODEL_DIR"):
        cfg["model_dir"] = os.environ["STT_MODEL_DIR"]
    return cfg


@dataclass
class EngineState:
    """Thread-safe shared state between the HTTP server, loader, and tray UI."""

    model_name: str
    device: str
    compute_type: str
    host: str
    port: int
    model_dir: Path
    status: str = "starting"  # starting | downloading | loading | warming_up | ready | error
    detail: str = "起動中..."
    download_progress: int | None = None  # 0..100 when downloading
    error_message: str | None = None
    model: Any = None
    lock: threading.Lock = field(default_factory=threading.Lock)
    transcribe_lock: threading.Lock = field(default_factory=threading.Lock)
    _listeners: list[Callable[[], None]] = field(default_factory=list)

    def add_listener(self, cb: Callable[[], None]) -> None:
        with self.lock:
            self._listeners.append(cb)

    def update(
        self,
        *,
        status: str | None = None,
        detail: str | None = None,
        download_progress: int | None = ...,  # type: ignore[assignment]
        error_message: str | None = ...,  # type: ignore[assignment]
        model: Any = ...,
    ) -> None:
        with self.lock:
            if status is not None:
                self.status = status
            if detail is not None:
                self.detail = detail
            if download_progress is not ...:
                self.download_progress = download_progress
            if error_message is not ...:
                self.error_message = error_message
            if model is not ...:
                self.model = model
            listeners = list(self._listeners)
        for cb in listeners:
            try:
                cb()
            except Exception:
                pass

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return {
                "status": self.status,
                "detail": self.detail,
                "download_progress": self.download_progress,
                "error_message": self.error_message,
                "ready": self.status == "ready" and self.model is not None,
                "model": self.model_name,
                "device": self.device,
                "compute_type": self.compute_type,
                "host": self.host,
                "port": self.port,
            }

    def status_label_ja(self) -> str:
        snap = self.snapshot()
        st = snap["status"]
        if st == "downloading":
            pct = snap["download_progress"]
            if pct is not None:
                return f"モデル DL 中 ({pct}%)"
            return "モデル DL 中..."
        if st == "loading":
            return "モデル読み込み中..."
        if st == "warming_up":
            return "ウォームアップ中..."
        if st == "ready":
            return f"待機中 ({snap['host']}:{snap['port']})"
        if st == "error":
            return f"エラー: {snap['error_message'] or '起動失敗'}"
        return "起動中..."


def make_native_handler(
    state: EngineState,
    beam_size: int = 5,
    vad_filter: bool = True,
    logger: logging.Logger | None = None,
):
    log = logger or logging.getLogger(APP_NAME)

    class NativeSTTHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            log.info("[http] %s - %s", self.address_string(), format % args)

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

            snap = state.snapshot()
            if not snap["ready"]:
                payload: dict[str, Any] = {
                    "status": "unavailable",
                    "state": snap["status"],
                    "detail": snap["detail"],
                }
                if snap["download_progress"] is not None:
                    payload["download_progress"] = snap["download_progress"]
                if snap["error_message"]:
                    payload["error"] = snap["error_message"]
                self._send_json(503, payload)
                return

            self._send_json(
                200,
                {
                    "status": "ok",
                    "model": snap["model"],
                    "device": snap["device"],
                    "compute_type": snap["compute_type"],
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

            with state.lock:
                model = state.model
                ready = state.status == "ready" and model is not None
            if not ready:
                self._send_json(
                    503,
                    {"error": "engine_not_ready", "state": state.snapshot()["status"]},
                )
                return

            t0 = time.monotonic()
            try:
                with state.transcribe_lock:
                    segments, _info = model.transcribe(
                        io.BytesIO(raw_body),
                        language=FIXED_LANGUAGE,
                        beam_size=beam_size,
                        vad_filter=vad_filter,
                    )
                    text = "".join(seg.text for seg in segments).strip()
            except Exception as exc:
                log.exception("STT inference error")
                self._send_json(500, {"error": f"inference_error: {exc}"})
                return

            elapsed_ms = int((time.monotonic() - t0) * 1000)
            duration_sec = round(wav_info.duration_sec, 3)
            log.info(
                "STT ok duration_sec=%.3f elapsed_ms=%d chars=%d",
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
                extra_headers={"X-STT-Elapsed-Ms": str(elapsed_ms)},
            )

    return NativeSTTHandler


def _make_progress_tqdm(state: EngineState, logger: logging.Logger):
    """Create a tqdm subclass for huggingface_hub progress tracking (console-safe)."""
    from tqdm import tqdm as _BaseTqdm  # type: ignore[import-not-found]

    last_reported = {"pct": -1}

    class ProgressTqdm(_BaseTqdm):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            kwargs.setdefault("file", io.StringIO())
            kwargs.setdefault("disable", False)
            super().__init__(*args, **kwargs)

        def update(self, n: int | float = 1) -> bool | None:
            res = super().update(n)
            if self.total and self.total > 0:
                pct = min(100, int((self.n / self.total) * 100))
                if pct != last_reported["pct"] and (pct % 5 == 0 or pct == 100):
                    last_reported["pct"] = pct
                    state.update(
                        status="downloading",
                        detail=f"モデルをダウンロード中... ({pct}%)",
                        download_progress=pct,
                    )
                    logger.info("Model download progress: %d%% (%s)", pct, self.desc or "")
            return res

    return ProgressTqdm


def load_and_warmup_model(
    state: EngineState,
    *,
    beam_size: int,
    warmup_on_start: bool,
    logger: logging.Logger,
) -> None:
    """Download (if needed), load WhisperModel, and run optional silence warmup."""
    try:
        model_dir = state.model_dir
        model_dir.mkdir(parents=True, exist_ok=True)
        os.environ["HF_HOME"] = str(model_dir)
        os.environ["HF_HUB_CACHE"] = str(model_dir)
        os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

        if not _is_ascii(str(model_dir)):
            logger.warning(
                "model_dir contains non-ASCII characters (%s); CTranslate2 may fail on Windows",
                model_dir,
            )

        state.update(
            status="downloading",
            detail=f"モデル ({state.model_name}) を準備中...",
            download_progress=0,
        )
        logger.info(
            "Preparing WhisperModel(model=%s, device=%s, compute_type=%s, model_dir=%s)",
            state.model_name,
            state.device,
            state.compute_type,
            model_dir,
        )

        # Download model with progress tracking if it's a known model name (not a local dir)
        model_path_or_name = state.model_name
        if not Path(state.model_name).exists():
            from faster_whisper.utils import _MODELS  # type: ignore[import-not-found]
            import huggingface_hub  # type: ignore[import-not-found]

            repo_id = _MODELS.get(state.model_name, state.model_name)
            safe_name = state.model_name.replace("/", "_").replace("\\", "_")
            local_model_dir = model_dir / safe_name
            local_model_dir.mkdir(parents=True, exist_ok=True)
            allow_patterns = [
                "config.json",
                "preprocessor_config.json",
                "model.bin",
                "tokenizer.json",
                "vocabulary.*",
            ]

            if (local_model_dir / "model.bin").exists():
                logger.info("Using cached model directory: %s", local_model_dir)
                model_path_or_name = str(local_model_dir)
            else:
                t_dl = time.monotonic()
                # Use local_dir so huggingface_hub stores real files without symlinks
                # (avoids Windows WinError 448 untrusted mount point error in ProgramData).
                model_path_or_name = huggingface_hub.snapshot_download(
                    repo_id,
                    local_dir=str(local_model_dir),
                    allow_patterns=allow_patterns,
                    tqdm_class=_make_progress_tqdm(state, logger),
                )
                if not (Path(model_path_or_name) / "model.bin").exists():
                    logger.warning("model.bin missing in %s; retrying with force_download=True", model_path_or_name)
                    model_path_or_name = huggingface_hub.snapshot_download(
                        repo_id,
                        local_dir=str(local_model_dir),
                        allow_patterns=allow_patterns,
                        force_download=True,
                        tqdm_class=_make_progress_tqdm(state, logger),
                    )
                logger.info("Model files ready in %.2fs: %s", time.monotonic() - t_dl, model_path_or_name)

            # Clean up legacy HF symlink cache folders (models--*) if present
            for legacy_dir in model_dir.glob("models--*"):
                if legacy_dir.is_dir():
                    logger.info("Removing legacy HF cache directory: %s", legacy_dir)
                    shutil.rmtree(legacy_dir, ignore_errors=True)

        state.update(
            status="loading",
            detail=f"モデル ({state.model_name}) を読み込み中...",
            download_progress=None,
        )
        from faster_whisper import WhisperModel  # type: ignore[import-not-found]

        t_load = time.monotonic()
        model = WhisperModel(
            model_path_or_name,
            device=state.device,
            compute_type=state.compute_type,
            download_root=str(model_dir),
        )
        logger.info("WhisperModel loaded in %.2fs", time.monotonic() - t_load)

        if warmup_on_start:
            state.update(status="warming_up", detail="起動時ウォームアップ中...")
            logger.info("Running startup silence warmup...")
            t_warm = time.monotonic()
            silence_wav = make_silence_wav(duration_sec=0.5, sample_rate=16000)
            segments, _ = model.transcribe(
                io.BytesIO(silence_wav),
                language=FIXED_LANGUAGE,
                beam_size=beam_size,
                vad_filter=False,
            )
            _ = list(segments)
            logger.info("Warmup completed in %.2fs", time.monotonic() - t_warm)

        state.update(
            status="ready",
            detail=f"待機中 (http://{state.host}:{state.port})",
            download_progress=None,
            error_message=None,
            model=model,
        )
        logger.info("LocalSTTBridge is ready on http://%s:%d", state.host, state.port)
    except Exception as exc:
        logger.exception("Failed to initialize WhisperModel")
        state.update(
            status="error",
            detail=f"初期化エラー: {exc}",
            download_progress=None,
            error_message=str(exc),
        )


def _create_tray_image(status: str):
    """Generate a simple 64x64 status icon using Pillow."""
    from PIL import Image, ImageDraw  # type: ignore[import-not-found]

    color_map = {
        "ready": (34, 197, 94, 255),       # green
        "downloading": (59, 130, 246, 255),  # blue
        "loading": (245, 158, 11, 255),    # amber
        "warming_up": (245, 158, 11, 255), # amber
        "error": (239, 68, 68, 255),       # red
    }
    fill = color_map.get(status, (148, 163, 184, 255))

    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    # Outer badge circle
    draw.ellipse((4, 4, 60, 60), fill=fill, outline=(255, 255, 255, 230), width=3)
    # Simple microphone glyph
    draw.rounded_rectangle((24, 14, 40, 36), radius=8, fill=(255, 255, 255, 255))
    draw.arc((18, 22, 46, 44), start=0, end=180, fill=(255, 255, 255, 255), width=3)
    draw.line((32, 44, 32, 51), fill=(255, 255, 255, 255), width=3)
    draw.line((24, 51, 40, 51), fill=(255, 255, 255, 255), width=3)
    return img


def _open_path_in_os(path: Path) -> None:
    if sys.platform == "win32":
        os.startfile(str(path))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


def run_tray_loop(
    state: EngineState,
    *,
    config_path: Path,
    log_path: Path,
    on_quit: Callable[[], None],
    logger: logging.Logger,
) -> None:
    """Run the Windows system tray icon loop (blocks until user quits)."""
    import pystray  # type: ignore[import-not-found]

    def get_status_text(_item: Any) -> str:
        return f"状態: {state.status_label_ja()}"

    def open_config(_icon: Any, _item: Any) -> None:
        try:
            if not config_path.exists():
                config_path.write_text(
                    json.dumps(
                        {
                            "host": state.host,
                            "port": state.port,
                            "model": state.model_name,
                            "device": state.device,
                            "compute_type": state.compute_type,
                            "warmup_on_start": True,
                            "beam_size": 5,
                            "vad_filter": True,
                            "model_dir": str(state.model_dir),
                        },
                        indent=2,
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
            _open_path_in_os(config_path)
        except Exception as exc:
            logger.warning("Failed to open config: %s", exc)

    def open_model_dir(_icon: Any, _item: Any) -> None:
        try:
            state.model_dir.mkdir(parents=True, exist_ok=True)
            _open_path_in_os(state.model_dir)
        except Exception as exc:
            logger.warning("Failed to open model_dir: %s", exc)

    def open_log(_icon: Any, _item: Any) -> None:
        try:
            if log_path.exists():
                _open_path_in_os(log_path)
            else:
                _open_path_in_os(log_path.parent)
        except Exception as exc:
            logger.warning("Failed to open log: %s", exc)

    def quit_action(icon: Any, _item: Any) -> None:
        logger.info("Quit requested from tray menu")
        on_quit()
        icon.stop()

    menu = pystray.Menu(
        pystray.MenuItem(get_status_text, None, enabled=False),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("設定ファイルを開く (config.json)", open_config),
        pystray.MenuItem("モデルフォルダを開く", open_model_dir),
        pystray.MenuItem("ログを開く", open_log),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("終了", quit_action),
    )

    icon = pystray.Icon(
        APP_NAME,
        icon=_create_tray_image(state.snapshot()["status"]),
        title=f"{APP_NAME} - {state.status_label_ja()}",
        menu=menu,
    )

    def refresh_icon() -> None:
        snap = state.snapshot()
        icon.icon = _create_tray_image(snap["status"])
        icon.title = f"{APP_NAME} - {state.status_label_ja()}"
        try:
            icon.update_menu()
        except Exception:
            pass

    state.add_listener(refresh_icon)
    icon.run()


def setup_logging(headless: bool, log_path: Path) -> logging.Logger:
    logger = logging.getLogger(APP_NAME)
    logger.setLevel(logging.INFO)
    logger.handlers.clear()

    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")

    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        fh = logging.FileHandler(log_path, encoding="utf-8")
        fh.setFormatter(fmt)
        logger.addHandler(fh)
    except OSError:
        pass

    if headless and sys.stdout is not None:
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(fmt)
        logger.addHandler(sh)

    return logger


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    default_cfg = get_app_dir() / "config.json"
    parser = argparse.ArgumentParser(
        description=f"{APP_NAME} v{APP_VERSION}: Windows native Japanese-fixed STT server"
    )
    parser.add_argument("--config", type=Path, default=default_cfg, help="Path to config.json")
    parser.add_argument("--host", type=str, default=None, help="Bind host override")
    parser.add_argument("--port", type=int, default=None, help="Bind port override")
    parser.add_argument("--model", type=str, default=None, help="Whisper model size/path override")
    parser.add_argument("--device", type=str, default=None, help="Device override (cpu / cuda)")
    parser.add_argument("--compute-type", type=str, default=None, help="Compute type override (int8 / float16)")
    parser.add_argument("--model-dir", type=str, default=None, help="ASCII directory for model cache")
    parser.add_argument("--no-warmup", action="store_true", help="Skip startup silence warmup")
    parser.add_argument(
        "--headless",
        action="store_true",
        help="Run without system tray icon (for Desktop Mascot for Muse child-process mode)",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    cfg = load_app_config(args.config)

    host = args.host or str(cfg.get("host", "0.0.0.0"))
    port = args.port or int(cfg.get("port", 8081))
    model_name = args.model or str(cfg.get("model", "small"))
    device = args.device or str(cfg.get("device", "cpu"))
    compute_type = args.compute_type or str(cfg.get("compute_type", "int8"))
    beam_size = int(cfg.get("beam_size", 5))
    vad_filter = bool(cfg.get("vad_filter", True))
    warmup_on_start = bool(cfg.get("warmup_on_start", True)) and (not args.no_warmup)
    model_dir = resolve_ascii_model_dir(args.model_dir or str(cfg.get("model_dir", "")).strip() or None)

    log_path = model_dir.parent / "local_stt_bridge.log"
    logger = setup_logging(headless=args.headless, log_path=log_path)
    logger.info(
        "Starting %s v%s (mode=%s, host=%s, port=%d, model=%s, device=%s, compute_type=%s, language=%s, model_dir=%s)",
        APP_NAME,
        APP_VERSION,
        "headless" if args.headless else "tray",
        host,
        port,
        model_name,
        device,
        compute_type,
        FIXED_LANGUAGE,
        model_dir,
    )

    state = EngineState(
        model_name=model_name,
        device=device,
        compute_type=compute_type,
        host=host,
        port=port,
        model_dir=model_dir,
    )

    httpd = ThreadingHTTPServer(
        (host, port),
        make_native_handler(state, beam_size=beam_size, vad_filter=vad_filter, logger=logger),
    )

    shutdown_event = threading.Event()

    def shutdown_server() -> None:
        if not shutdown_event.is_set():
            shutdown_event.set()
            logger.info("Shutting down HTTP server...")
            threading.Thread(target=httpd.shutdown, daemon=True).start()

    server_thread = threading.Thread(target=httpd.serve_forever, name="http-server", daemon=True)
    server_thread.start()
    logger.info("HTTP server listening on http://%s:%d (model initializing in background)", host, port)

    loader_thread = threading.Thread(
        target=load_and_warmup_model,
        kwargs={
            "state": state,
            "beam_size": beam_size,
            "warmup_on_start": warmup_on_start,
            "logger": logger,
        },
        name="model-loader",
        daemon=True,
    )
    loader_thread.start()

    if args.headless:
        def _handle_signal(signum: int, _frame: Any) -> None:
            logger.info("Received signal %s, shutting down...", signum)
            shutdown_server()

        signal.signal(signal.SIGINT, _handle_signal)
        if hasattr(signal, "SIGTERM"):
            signal.signal(signal.SIGTERM, _handle_signal)

        try:
            while not shutdown_event.is_set():
                shutdown_event.wait(timeout=0.5)
        except KeyboardInterrupt:
            shutdown_server()
        finally:
            httpd.server_close()
            logger.info("Stopped.")
    else:
        try:
            run_tray_loop(
                state,
                config_path=args.config,
                log_path=log_path,
                on_quit=shutdown_server,
                logger=logger,
            )
        finally:
            shutdown_server()
            httpd.server_close()
            logger.info("Stopped.")


if __name__ == "__main__":
    main()
