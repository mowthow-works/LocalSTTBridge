#!/usr/bin/env bash
set -euo pipefail

VENV_DIR="${1:-$HOME/venvs/local-stt-bridge}"
UV_BIN="${UV_BIN:-$(command -v uv || true)}"
if [ -z "$UV_BIN" ] && [ -x "$HOME/.local/bin/uv" ]; then
  UV_BIN="$HOME/.local/bin/uv"
fi

if [ -z "$UV_BIN" ]; then
  echo "[setup_wsl_env] ERROR: uv not found. Install uv first: https://docs.astral.sh/uv/" >&2
  exit 1
fi

echo "[setup_wsl_env] Using uv: $UV_BIN"
echo "[setup_wsl_env] Ensuring venv (Python 3.12) at: $VENV_DIR"
mkdir -p "$(dirname "$VENV_DIR")"
if [ ! -x "$VENV_DIR/bin/python" ]; then
  "$UV_BIN" venv --python 3.12 "$VENV_DIR"
fi

echo "[setup_wsl_env] Installing faster-whisper (with compatible av<16) into $VENV_DIR..."
"$UV_BIN" pip install --python "$VENV_DIR/bin/python" faster-whisper "av>=11,<16"

echo "[setup_wsl_env] Verifying faster-whisper import and audio decode..."
"$VENV_DIR/bin/python" -c "import av, faster_whisper; from faster_whisper.audio import decode_audio; print('faster_whisper:', faster_whisper.__version__, 'av:', av.__version__)"
echo "[setup_wsl_env] Done."
