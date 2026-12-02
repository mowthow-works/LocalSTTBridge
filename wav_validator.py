#!/usr/bin/env python3
"""WAV validation and synthesis helpers using only the Python standard library."""

from __future__ import annotations

import io
import wave
from dataclasses import dataclass


@dataclass(frozen=True)
class WavInfo:
    """Validated PCM WAV metadata."""

    sample_rate: int
    channels: int
    sample_width: int
    num_frames: int
    duration_sec: float


def validate_wav(raw_bytes: bytes) -> WavInfo:
    """Validate WAV header and PCM payload, returning parsed metadata."""
    if not raw_bytes or len(raw_bytes) < 44:
        raise ValueError("empty or too short wav data")
    if raw_bytes[:4] != b"RIFF" or raw_bytes[8:12] != b"WAVE":
        raise ValueError("missing RIFF/WAVE header")

    try:
        with wave.open(io.BytesIO(raw_bytes), "rb") as wf:
            channels = wf.getnchannels()
            sample_width = wf.getsampwidth()
            sample_rate = wf.getframerate()
            num_frames = wf.getnframes()

            if channels <= 0:
                raise ValueError(f"invalid channel count: {channels}")
            if sample_width not in (1, 2, 3, 4):
                raise ValueError(f"unsupported sample width: {sample_width}")
            if sample_rate <= 0:
                raise ValueError(f"invalid sample rate: {sample_rate}")
            if num_frames <= 0:
                raise ValueError("wav contains zero audio frames")

            first_frame = wf.readframes(1)
            if len(first_frame) < channels * sample_width:
                raise ValueError("truncated wav audio frames")
    except ValueError:
        raise
    except (wave.Error, EOFError) as exc:
        raise ValueError(f"malformed wav stream: {exc}") from exc

    duration_sec = num_frames / float(sample_rate)
    return WavInfo(
        sample_rate=sample_rate,
        channels=channels,
        sample_width=sample_width,
        num_frames=num_frames,
        duration_sec=duration_sec,
    )


def make_silence_wav(duration_sec: float = 0.5, sample_rate: int = 16000) -> bytes:
    """Create a 16-bit mono PCM silence WAV payload for warmup or testing."""
    num_frames = max(1, int(round(duration_sec * sample_rate)))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00\x00" * num_frames)
    return buf.getvalue()
