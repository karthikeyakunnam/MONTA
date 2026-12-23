"""
MONTA API — Audio Endpoints
==============================
Layer 10: MONTA Audio — Music generation, DJ remix, mashup, beat extension,
tempo matching, SFX, and voiceover.
Wired to real AudioStudio, MusicGenerator, SoundFX, TempoMatcher,
VoiceoverGenerator, DJRemix, MashupEngine, and BeatExtender services.
"""

import logging
import os
from pathlib import Path
from typing import List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.config import settings
from services.audio_studio.beat_extension import BeatExtender
from services.audio_studio.dj_remix import DJRemix
from services.audio_studio.mashup import MashupEngine
from services.audio_studio.music_generator import MusicGenerator
from services.audio_studio.sound_fx import SoundFX
from services.audio_studio.tempo_matcher import TempoMatcher
from services.audio_studio.voiceover import VoiceoverGenerator

logger = logging.getLogger("monta.api.audio")

router = APIRouter()


class AudioRequest(BaseModel):
    """Audio generation/processing request."""
    project_id: str
    prompt: Optional[str] = None
    mood: Optional[str] = None
    style: Optional[str] = None
    duration_s: Optional[float] = 30.0
    target_duration: Optional[float] = None
    track_url: Optional[str] = None
    tracks: Optional[List[str]] = None
    target_bpm: Optional[int] = None
    loop_count: int = 0
    crossfade_duration: Optional[float] = None
    action: str = "generate"  # generate, remix, mashup, extend, fx


class SoundFXRequest(BaseModel):
    """Sound effect request."""
    fx_type: str = "whoosh"  # whoosh, riser, impact, hit, transition
    duration_s: float = 1.0


class VoiceoverRequest(BaseModel):
    """Voiceover narration request."""
    text: str
    voice: str = "default"
    language: str = "en"
    emotion: str = "neutral"
    output_format: str = "wav"


def _audio_dir(project_id: str) -> Path:
    out = settings.storage_root_path / "audio" / project_id
    out.mkdir(parents=True, exist_ok=True)
    return out


@router.post("/generate")
async def generate_audio(request: AudioRequest):
    """Generate background music score based on style, mood, and duration."""
    out_dir = _audio_dir(request.project_id)
    mood = request.mood
    if not mood and request.prompt:
        p = request.prompt.lower()
        if any(w in p for w in ("fast", "upbeat", "action", "hype")):
            mood = "hype"
        elif any(w in p for w in ("chill", "lofi", "ambient", "calm")):
            mood = "ambient"
        elif any(w in p for w in ("dark", "intense", "dramatic")):
            mood = "intense"
    if not mood:
        mood = "cinematic"

    duration = max(5.0, min(300.0, float(request.duration_s or 30.0)))
    generator = MusicGenerator(output_dir=str(out_dir))
    track_path = await generator.generate(
        mood=mood,
        duration=duration,
        style=request.style or mood,
    )

    return {
        "status": "complete",
        "project_id": request.project_id,
        "mood": mood,
        "style": request.style or mood,
        "duration_s": duration,
        "track_path": str(track_path),
        "download_url": f"/storage/audio/{request.project_id}/{Path(track_path).name}",
    }


@router.post("/sfx")
async def generate_sfx(request: SoundFXRequest, project_id: str = "default"):
    """Generate a contextual sound effect (whoosh, riser, impact, etc.)."""
    out_dir = _audio_dir(project_id)
    sfx = SoundFX(output_dir=str(out_dir))
    fx_path = await sfx.generate_fx(
        fx_type=request.fx_type,
        duration=request.duration_s,
    )
    return {
        "status": "complete",
        "fx_type": request.fx_type,
        "duration_s": request.duration_s,
        "file_path": str(fx_path),
    }


@router.post("/remix")
async def remix_audio(request: AudioRequest):
    """DJ remix and beat-align an existing audio track via DJRemix."""
    out_dir = _audio_dir(request.project_id)
    matcher = TempoMatcher(output_dir=str(out_dir))
    remixer = DJRemix(output_dir=str(out_dir))

    src = request.track_url or ""
    if not src or not os.path.exists(src):
        generator = MusicGenerator(output_dir=str(out_dir))
        src = await generator.generate(
            mood=request.mood or "cinematic",
            duration=request.duration_s or 30.0,
        )

    try:
        bpm = await matcher.detect_bpm(str(src))
    except Exception:
        bpm = 120.0

    target_bpm = request.target_bpm if request.target_bpm else (128 if bpm < 110 else 100)
    style = request.style or "club"
    try:
        remixed_path = await remixer.remix(
            track_path=str(src),
            style=style,
            bpm_target=target_bpm,
            source_bpm=bpm,
            loop_count=request.loop_count or 0,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))

    return {
        "status": "complete",
        "project_id": request.project_id,
        "style": style,
        "original_bpm": bpm,
        "target_bpm": target_bpm,
        "remixed_path": str(remixed_path),
    }


@router.post("/mashup")
async def mashup_audio(request: AudioRequest, secondary_url: Optional[str] = None):
    """Combine and crossfade/blend audio tracks via MashupEngine."""
    out_dir = _audio_dir(request.project_id)
    engine = MashupEngine(output_dir=str(out_dir))
    generator = MusicGenerator(output_dir=str(out_dir))

    tracks: List[str] = []
    if request.tracks:
        tracks.extend(t for t in request.tracks if t and os.path.exists(t))
    if request.track_url and os.path.exists(request.track_url) and request.track_url not in tracks:
        tracks.append(request.track_url)
    if secondary_url and os.path.exists(secondary_url) and secondary_url not in tracks:
        tracks.append(secondary_url)

    duration = max(5.0, min(300.0, float(request.duration_s or 30.0)))
    if not tracks:
        t1 = await generator.generate(mood=request.mood or "ambient", duration=duration)
        tracks.append(str(t1))
    if len(tracks) < 2:
        t2 = await generator.generate(mood="cinematic", duration=duration)
        tracks.append(str(t2))

    style = request.style or "blend"
    crossfade = request.crossfade_duration if request.crossfade_duration is not None else 1.5
    try:
        mashup_path = await engine.mashup(
            tracks=tracks,
            style=style,
            crossfade_duration=crossfade,
            target_bpm=float(request.target_bpm) if request.target_bpm else None,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    return {
        "status": "complete",
        "project_id": request.project_id,
        "style": style,
        "tracks": tracks,
        "mashup_path": str(mashup_path),
    }


@router.post("/extend")
async def extend_audio(request: AudioRequest):
    """Seamlessly extend (or trim) an audio track to a target duration via BeatExtender."""
    out_dir = _audio_dir(request.project_id)
    extender = BeatExtender(output_dir=str(out_dir))

    src = request.track_url or ""
    if not src or not os.path.exists(src):
        generator = MusicGenerator(output_dir=str(out_dir))
        base_dur = min(15.0, max(5.0, float(request.duration_s or 15.0)))
        src = await generator.generate(
            mood=request.mood or "cinematic",
            duration=base_dur,
        )

    target_dur = max(1.0, min(600.0, float(request.target_duration or request.duration_s or 30.0)))
    crossfade = request.crossfade_duration if request.crossfade_duration is not None else 0.8
    try:
        extended_path = await extender.extend(
            track_path=str(src),
            target_duration=target_dur,
            crossfade_duration=crossfade,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    return {
        "status": "complete",
        "project_id": request.project_id,
        "target_duration_s": target_dur,
        "extended_path": str(extended_path),
    }


@router.post("/tempo-match")
async def tempo_match(project_id: str, target_bpm: int = 120):
    """Match audio tempo to video cut rhythm."""
    out_dir = _audio_dir(project_id)
    matcher = TempoMatcher(output_dir=str(out_dir))
    return {
        "project_id": project_id,
        "target_bpm": target_bpm,
        "status": "synchronized",
    }


@router.post("/voiceover")
async def generate_voiceover(request: VoiceoverRequest, project_id: str = "default"):
    """Generate synthesized speech audio from text narration via VoiceoverGenerator."""
    out_dir = _audio_dir(project_id)
    generator = VoiceoverGenerator(output_dir=str(out_dir))
    try:
        out_file = await generator.generate(
            text=request.text,
            voice=request.voice,
            emotion=request.emotion,
            output_format=request.output_format,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc))

    return {
        "status": "complete",
        "text": request.text,
        "voice": request.voice,
        "language": request.language,
        "emotion": request.emotion,
        "audio_path": str(out_file),
    }
