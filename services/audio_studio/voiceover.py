"""
MONTA Audio — Voiceover Generator
====================================
Generates AI/local TTS voiceover narration.
Supports:
  1. OpenAI-compatible TTS HTTP API when explicitly configured (api_url + api_key).
  2. macOS offline ``say`` synthesis (converted & normalized via FFmpeg).
  3. Linux/cross-platform ``espeak-ng`` offline synthesis (converted & normalized via FFmpeg).

All outputs are normalized to 48 kHz stereo WAV/MP3/M4A with peak limiting (< 0 dBFS).
"""

import asyncio
import logging
import os
import shutil
import tempfile
import uuid
from pathlib import Path
from typing import Optional

logger = logging.getLogger("monta.audio.voiceover")

# Emotion -> (macOS say WPM, espeak-ng WPM, espeak-ng pitch, EQ/filter chain)
_EMOTION_PRESETS: dict[str, tuple[int, int, int, str]] = {
    "neutral": (175, 160, 50, "highpass=f=80,lowpass=f=12000"),
    "excited": (195, 180, 58, "highpass=f=90,treble=g=2.5,lowpass=f=14000"),
    "energetic": (195, 180, 56, "highpass=f=90,treble=g=2.0,lowpass=f=14000"),
    "hype": (200, 185, 58, "highpass=f=90,treble=g=3.0,lowpass=f=14000"),
    "calm": (152, 140, 46, "highpass=f=70,lowpass=f=9500"),
    "soft": (150, 138, 46, "highpass=f=70,lowpass=f=9000"),
    "emotional": (155, 142, 47, "highpass=f=75,lowpass=f=10000"),
    "dramatic": (158, 145, 42, "highpass=f=65,bass=g=2.5,lowpass=f=11000"),
    "intense": (172, 162, 44, "highpass=f=75,bass=g=2.0,treble=g=1.5,lowpass=f=12000"),
    "inspiring": (168, 155, 52, "highpass=f=80,treble=g=1.5,lowpass=f=12000"),
}

_OPENAI_VOICES = {"alloy", "ash", "coral", "echo", "fable", "onyx", "nova", "sage", "shimmer"}
_MACOS_VOICE_ALIASES: dict[str, Optional[str]] = {
    "default": None,
    "narrator": None,
    "male": "Daniel",
    "female": "Samantha",
    "alloy": None,
    "onyx": "Daniel",
    "nova": "Samantha",
}
_ESPEAK_VOICE_ALIASES: dict[str, str] = {
    "default": "en",
    "narrator": "en",
    "male": "en+m3",
    "female": "en+f3",
}


class VoiceoverGenerator:
    """Generate TTS voiceover narration locally or via an OpenAI-compatible TTS API."""

    def __init__(
        self,
        ffmpeg_bin: str = "ffmpeg",
        output_dir: Optional[str] = None,
        api_url: Optional[str] = None,
        api_key: Optional[str] = None,
        model: str = "tts-1",
        say_bin: Optional[str] = None,
        espeak_bin: Optional[str] = None,
    ):
        self.ffmpeg_bin = ffmpeg_bin
        self.output_dir = output_dir or tempfile.gettempdir()
        self.api_url = api_url or os.getenv("MONTA_TTS_API_URL")
        self.api_key = api_key or os.getenv("MONTA_TTS_API_KEY")
        self.model = model
        self.say_bin = say_bin if say_bin is not None else shutil.which("say")
        self.espeak_bin = espeak_bin if espeak_bin is not None else shutil.which("espeak-ng")

    async def generate(
        self,
        text: str,
        voice: str = "default",
        emotion: str = "neutral",
        output_path: Optional[str] = None,
        output_format: str = "wav",
    ) -> str:
        """Generate normalized voiceover audio from text.

        Args:
            text: Narration script to synthesize.
            voice: Voice identifier ('default', 'male', 'female', macOS voice name, or OpenAI voice).
            emotion: Delivery emotion preset ('neutral', 'excited', 'calm', 'dramatic', etc.).
            output_path: Optional target output path. Extension determines codec if provided.
            output_format: Output format when output_path is omitted ('wav', 'mp3', 'm4a').

        Returns:
            Absolute path to the normalized audio file.
        """
        cleaned = (text or "").strip()
        if not cleaned:
            raise ValueError("Voiceover text cannot be empty")

        fmt = output_format.lower().lstrip(".")
        if output_path:
            out_path = str(Path(output_path).resolve())
            ext = Path(out_path).suffix.lower().lstrip(".")
            if ext in ("wav", "mp3", "m4a"):
                fmt = ext
        else:
            if fmt not in ("wav", "mp3", "m4a"):
                fmt = "wav"
            Path(self.output_dir).mkdir(parents=True, exist_ok=True)
            out_path = str(Path(self.output_dir) / f"voiceover_{uuid.uuid4().hex[:8]}.{fmt}")

        say_wpm, espeak_wpm, espeak_pitch, eq_filter = _EMOTION_PRESETS.get(
            (emotion or "neutral").lower(), _EMOTION_PRESETS["neutral"]
        )

        raw_path: Optional[str] = None
        try:
            if self.api_url and self.api_key:
                raw_path = await self._synthesize_openai_api(cleaned, voice)
            elif self.say_bin:
                raw_path = await self._synthesize_macos_say(cleaned, voice, say_wpm)
            elif self.espeak_bin:
                raw_path = await self._synthesize_espeak(cleaned, voice, espeak_wpm, espeak_pitch)
            else:
                raise RuntimeError(
                    "No TTS backend available: install macOS 'say', 'espeak-ng', "
                    "or configure MONTA_TTS_API_URL and MONTA_TTS_API_KEY."
                )

            await self._normalize_audio(raw_path, out_path, fmt, eq_filter)
            logger.info("Generated voiceover (%s, %s) -> %s", voice, emotion, out_path)
            return out_path
        finally:
            if raw_path and os.path.exists(raw_path):
                try:
                    os.unlink(raw_path)
                except OSError:
                    pass

    async def _synthesize_openai_api(self, text: str, voice: str) -> str:
        """Synthesize speech using an OpenAI-compatible /audio/speech endpoint."""
        import httpx

        api_voice = voice.lower() if voice.lower() in _OPENAI_VOICES else "alloy"
        endpoint = self.api_url.rstrip("/")
        if not endpoint.endswith("/audio/speech"):
            endpoint = f"{endpoint}/audio/speech"

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self.model,
            "input": text,
            "voice": api_voice,
            "response_format": "mp3",
        }
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(endpoint, headers=headers, json=payload)
            resp.raise_for_status()
            raw_file = Path(self.output_dir) / f"_vo_raw_{uuid.uuid4().hex[:8]}.mp3"
            raw_file.write_bytes(resp.content)
            return str(raw_file)

    async def _synthesize_macos_say(self, text: str, voice: str, rate_wpm: int) -> str:
        """Synthesize speech locally with macOS `say` into an AIFF temp file."""
        raw_file = Path(self.output_dir) / f"_vo_raw_{uuid.uuid4().hex[:8]}.aiff"
        resolved_voice = _MACOS_VOICE_ALIASES.get(voice.lower(), voice)

        async def _run_say(v: Optional[str]) -> tuple[int, str]:
            cmd = [self.say_bin, "-r", str(rate_wpm), "-o", str(raw_file)]
            if v:
                cmd.extend(["-v", v])
            cmd.append(text)
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            _, stderr = await proc.communicate()
            return proc.returncode, stderr.decode(errors="replace").strip()

        rc, err = await _run_say(resolved_voice)
        if rc != 0 and resolved_voice is not None:
            logger.warning("macOS say voice '%s' unavailable (%s); falling back to default voice", resolved_voice, err)
            rc, err = await _run_say(None)
        if rc != 0:
            raise RuntimeError(f"macOS say TTS failed: {err}")
        return str(raw_file)

    async def _synthesize_espeak(self, text: str, voice: str, rate_wpm: int, pitch: int) -> str:
        """Synthesize speech locally with `espeak-ng` into a WAV temp file."""
        raw_file = Path(self.output_dir) / f"_vo_raw_{uuid.uuid4().hex[:8]}.wav"
        resolved_voice = _ESPEAK_VOICE_ALIASES.get(voice.lower(), voice)
        cmd = [
            self.espeak_bin,
            "-v", resolved_voice,
            "-s", str(rate_wpm),
            "-p", str(pitch),
            "-w", str(raw_file),
            text,
        ]
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await proc.communicate()
        if proc.returncode != 0:
            raise RuntimeError(f"espeak-ng TTS failed: {stderr.decode(errors='replace').strip()}")
        return str(raw_file)

    async def _normalize_audio(self, input_path: str, output_path: str, fmt: str, eq_filter: str) -> None:
        """Normalize raw TTS output to 48 kHz stereo with safe peak limiting (< 0 dBFS)."""
        af = (
            f"{eq_filter},"
            "loudnorm=I=-16:TP=-1.5:LRA=11,"
            "alimiter=limit=0.90:attack=5:release=50,"
            "aformat=sample_rates=48000:channel_layouts=stereo"
        )
        codec_args = {
            "wav": ["-c:a", "pcm_s16le"],
            "mp3": ["-c:a", "libmp3lame", "-b:a", "192k"],
            "m4a": ["-c:a", "aac", "-b:a", "192k"],
        }.get(fmt, ["-c:a", "pcm_s16le"])

        cmd = [
            self.ffmpeg_bin,
            "-y",
            "-v", "error",
            "-i", input_path,
            "-af", af,
            *codec_args,
            output_path,
        ]
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await proc.communicate()
        if proc.returncode != 0:
            raise RuntimeError(f"FFmpeg voiceover normalization failed: {stderr.decode(errors='replace').strip()}")
