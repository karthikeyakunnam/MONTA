"""
MONTA — Product Expansion Test Suite
=======================================
Covers:
  1. Audio Studio Expansion: TTS Voiceover, DJ Remix, Mashup, Beat Extension
  2. Qdrant Semantic Memory: Embeddings + MontaQdrantClient search/upsert/filter
  3. Multilingual Prompts: Indian languages (native scripts + Romanized)
"""

import json
import math
import shutil
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from memory.embeddings import EmbeddingGenerator, cosine_similarity
from memory.qdrant_client import MontaQdrantClient
from services.audio_studio.beat_extension import BeatExtender
from services.audio_studio.dj_remix import DJRemix, build_atempo_chain
from services.audio_studio.mashup import MashupEngine
from services.audio_studio.music_generator import MusicGenerator
from services.audio_studio.voiceover import VoiceoverGenerator
from services.prompt_engine.lexical_extractor import LexicalIntentExtractor
from services.prompt_engine.normalizer import detect_languages, normalize

HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
HAS_LOCAL_TTS = bool(shutil.which("say") or shutil.which("espeak-ng"))


def _ffprobe_audio(path: str) -> dict:
    res = subprocess.run(
        [
            "ffprobe", "-v", "quiet", "-print_format", "json",
            "-show_streams", "-show_format", str(path),
        ],
        capture_output=True, text=True, timeout=30, check=True,
    )
    data = json.loads(res.stdout)
    streams = [s for s in data.get("streams", []) if s.get("codec_type") == "audio"]
    assert streams, f"No audio stream in {path}"
    s = streams[0]
    return {
        "duration_s": float(data["format"]["duration"]),
        "sample_rate": int(s["sample_rate"]),
        "channels": int(s["channels"]),
        "codec": s["codec_name"],
    }


def _max_volume_db(path: str) -> float:
    res = subprocess.run(
        ["ffmpeg", "-v", "info", "-i", str(path), "-af", "volumedetect", "-f", "null", "-"],
        capture_output=True, text=True, timeout=60,
    )
    for line in res.stderr.splitlines():
        if "max_volume:" in line:
            return float(line.split("max_volume:")[1].strip().replace(" dB", ""))
    raise AssertionError(f"volumedetect produced no max_volume for {path}")


# ===========================================================================
# 1. Audio Studio Expansion
# ===========================================================================

@pytest.mark.skipif(not (HAS_FFMPEG and HAS_LOCAL_TTS), reason="ffmpeg and local TTS required")
async def test_voiceover_local_wav_and_mp3(tmp_path):
    vg = VoiceoverGenerator(output_dir=str(tmp_path))

    wav_path = await vg.generate("This is a test narration for MONTA.", voice="default", emotion="neutral", output_format="wav")
    assert Path(wav_path).exists() and wav_path.endswith(".wav")
    wav_info = _ffprobe_audio(wav_path)
    assert wav_info["sample_rate"] == 48000
    assert wav_info["channels"] == 2
    assert wav_info["duration_s"] > 0.5
    assert _max_volume_db(wav_path) < 0.0

    mp3_path = await vg.generate("High energy sports highlight!", voice="default", emotion="excited", output_format="mp3")
    assert Path(mp3_path).exists() and mp3_path.endswith(".mp3")
    mp3_info = _ffprobe_audio(mp3_path)
    assert mp3_info["sample_rate"] == 48000
    assert mp3_info["channels"] == 2
    assert _max_volume_db(mp3_path) < 0.0


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg required")
async def test_voiceover_empty_text_raises(tmp_path):
    vg = VoiceoverGenerator(output_dir=str(tmp_path))
    with pytest.raises(ValueError, match="empty"):
        await vg.generate("   ")


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg required")
async def test_voiceover_openai_api_path(tmp_path):
    """When api_url + api_key are configured, VoiceoverGenerator posts to /audio/speech and normalizes."""
    # Generate a real tiny MP3 payload via FFmpeg to return from the mocked HTTP endpoint
    sample_mp3 = tmp_path / "mock_api.mp3"
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=1.2",
            "-c:a", "libmp3lame", str(sample_mp3),
        ],
        check=True,
    )
    mock_bytes = sample_mp3.read_bytes()

    mock_resp = MagicMock()
    mock_resp.content = mock_bytes
    mock_resp.raise_for_status = MagicMock()

    mock_client = AsyncMock()
    mock_client.post = AsyncMock(return_value=mock_resp)
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=False)

    with patch("httpx.AsyncClient", return_value=mock_client):
        vg = VoiceoverGenerator(
            output_dir=str(tmp_path),
            api_url="https://api.example.test/v1",
            api_key="test-key",
        )
        out = await vg.generate("Narration via API", voice="nova", emotion="dramatic", output_format="wav")
        assert Path(out).exists()
        info = _ffprobe_audio(out)
        assert info["sample_rate"] == 48000
        assert info["channels"] == 2
        assert _max_volume_db(out) < 0.0
        mock_client.post.assert_awaited_once()
        call_url = mock_client.post.call_args.args[0]
        assert call_url == "https://api.example.test/v1/audio/speech"


def test_atempo_chain_decomposition():
    assert build_atempo_chain(1.0) == []
    assert build_atempo_chain(1.5) == ["atempo=1.5000"]
    assert build_atempo_chain(2.5) == ["atempo=2.0", "atempo=1.2500"]
    assert build_atempo_chain(0.4) == ["atempo=0.5", "atempo=0.8000"]


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg required")
async def test_dj_remix_styles_and_bpm(tmp_path):
    gen = MusicGenerator(output_dir=str(tmp_path))
    src = await gen.generate(mood="cinematic", duration=4.0)

    dj = DJRemix(output_dir=str(tmp_path))
    fast_out = await dj.remix(src, style="hype", bpm_target=160, source_bpm=120.0)
    slow_out = await dj.remix(src, style="lofi", bpm_target=90, source_bpm=120.0)
    loop_out = await dj.remix(src, style="club", loop_count=1)

    fast_info = _ffprobe_audio(fast_out)
    slow_info = _ffprobe_audio(slow_out)
    loop_info = _ffprobe_audio(loop_out)

    assert fast_info["sample_rate"] == 48000 and fast_info["channels"] == 2
    assert slow_info["sample_rate"] == 48000 and slow_info["channels"] == 2
    # Faster BPM => shorter duration; slower BPM => longer duration
    assert fast_info["duration_s"] < slow_info["duration_s"]
    assert loop_info["duration_s"] > 6.5
    assert _max_volume_db(fast_out) < 0.0
    assert _max_volume_db(slow_out) < 0.0

    with pytest.raises(FileNotFoundError):
        await dj.remix(str(tmp_path / "missing.m4a"), style="club")


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg required")
async def test_mashup_blend_and_crossfade(tmp_path):
    gen = MusicGenerator(output_dir=str(tmp_path))
    t1 = await gen.generate(mood="cinematic", duration=3.0)
    t2 = await gen.generate(mood="hype", duration=3.0)

    engine = MashupEngine(output_dir=str(tmp_path))

    blend_out = await engine.mashup([t1, t2], style="blend", target_bpm=120.0, track_bpms=[100.0, 140.0])
    blend_info = _ffprobe_audio(blend_out)
    assert blend_info["sample_rate"] == 48000
    assert blend_info["channels"] == 2
    assert _max_volume_db(blend_out) < 0.0

    cf_out = await engine.mashup([t1, t2], style="crossfade", crossfade_duration=1.0)
    cf_info = _ffprobe_audio(cf_out)
    assert cf_info["sample_rate"] == 48000
    assert cf_info["channels"] == 2
    # 3s + 3s - 1s crossfade ~= 5.0s
    assert cf_info["duration_s"] == pytest.approx(5.0, abs=0.6)
    assert _max_volume_db(cf_out) < 0.0

    with pytest.raises(ValueError):
        await engine.mashup([])
    with pytest.raises(FileNotFoundError):
        await engine.mashup([str(tmp_path / "nope.m4a")])


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg required")
async def test_beat_extender_extend_and_trim(tmp_path):
    gen = MusicGenerator(output_dir=str(tmp_path))
    short_track = await gen.generate(mood="intense", duration=2.5)

    extender = BeatExtender(output_dir=str(tmp_path))

    extended = await extender.extend(short_track, target_duration=7.5, crossfade_duration=0.6)
    ext_info = _ffprobe_audio(extended)
    assert ext_info["sample_rate"] == 48000
    assert ext_info["channels"] == 2
    assert ext_info["duration_s"] == pytest.approx(7.5, abs=0.5)
    assert _max_volume_db(extended) < 0.0

    trimmed = await extender.extend(short_track, target_duration=1.5)
    trim_info = _ffprobe_audio(trimmed)
    assert trim_info["duration_s"] == pytest.approx(1.5, abs=0.4)
    assert _max_volume_db(trimmed) < 0.0

    with pytest.raises(ValueError):
        await extender.extend(short_track, target_duration=0)
    with pytest.raises(FileNotFoundError):
        await extender.extend(str(tmp_path / "missing.m4a"), target_duration=5.0)


# ===========================================================================
# 2. Qdrant Semantic Memory
# ===========================================================================

async def test_embedding_generator_deterministic_and_semantic():
    gen = EmbeddingGenerator(dimension=384, use_transformer=False)
    assert gen.backend == "hash_ngram"
    assert gen.dimension == 384

    v1 = await gen.embed_text("cinematic wedding highlight slow motion romantic")
    v2 = await gen.embed_text("romantic wedding video slow motion cinema")
    v3 = await gen.embed_text("aggressive gym deadlift heavy trap bass workout")
    v_empty = await gen.embed_text("")

    assert len(v1) == 384
    assert len(v_empty) == 384
    assert all(x == 0.0 for x in v_empty)

    # L2 normalized
    norm1 = math.sqrt(sum(x * x for x in v1))
    assert norm1 == pytest.approx(1.0, abs=1e-5)

    # Deterministic across calls and batch
    batch = await gen.embed_batch([
        "cinematic wedding highlight slow motion romantic",
        "aggressive gym deadlift heavy trap bass workout",
    ])
    assert batch[0] == v1
    assert batch[1] == v3

    # Related description ranks much higher than unrelated description
    sim_related = cosine_similarity(v1, v2)
    sim_unrelated = cosine_similarity(v1, v3)
    assert sim_related > sim_unrelated + 0.25


async def test_qdrant_client_upsert_search_filter_delete():
    gen = EmbeddingGenerator(dimension=384, use_transformer=False)
    client = MontaQdrantClient(host="127.0.0.1", port=1, collection="test_monta_mem")
    assert client.using_fallback is True

    await client.setup_collection(vector_size=384)

    docs = [
        ("rec_wedding", "slow romantic Indian shaadi wedding highlight reel", {"genre": "wedding", "user": "u1"}),
        ("rec_gym", "fast aggressive gym workout deadlift motivation reel", {"genre": "fitness", "user": "u1"}),
        ("rec_travel", "cinematic mountain travel roadtrip sunrise drone shots", {"genre": "travel", "user": "u2"}),
    ]
    for doc_id, text, payload in docs:
        vec = await gen.embed_text(text)
        await client.store_embedding(doc_id, vec, payload)

    assert await client.count() == 3

    query_vec = await gen.embed_text("romantic wedding highlight slow")
    hits = await client.search_similar(query_vec, limit=3)
    assert len(hits) == 3
    assert hits[0]["id"] == "rec_wedding"
    assert hits[0]["payload"]["genre"] == "wedding"
    assert hits[0]["score"] > hits[1]["score"]

    # Payload filtering
    filtered = await client.search_similar(query_vec, limit=5, payload_filter={"user": "u2"})
    assert len(filtered) == 1
    assert filtered[0]["id"] == "rec_travel"

    # Deletion
    assert await client.delete_embedding("rec_gym") is True
    assert await client.count() == 2


# ===========================================================================
# 3. Multilingual Prompts (Indian Languages)
# ===========================================================================

@pytest.mark.parametrize(
    "prompt, expected_lang, expected_genre, expected_emotion, expected_pace",
    [
        # Hindi (Devanagari)
        ("शादी का वीडियो धीरे और भावुक बनाओ", "hi", "wedding", "emotional", "slow"),
        # Hinglish (Romanized Hindi)
        ("shaadi ka video dheere aur bhavuk banao", "hi-Latn", "wedding", "emotional", "slow"),
        # Telugu script
        ("పెళ్లి వీడియో మెల్లగా ప్రేమగా చేయి", "te", "wedding", "romantic", "slow"),
        # Tenglish (Romanized Telugu)
        ("pelli video melaga emotional ga cheyi", "te-Latn", "wedding", "emotional", "slow"),
        # Tamil script
        ("கல்யாணம் வீடியோ மெதுவாக உணர்ச்சிபூர்வமான", "ta", "wedding", "emotional", "slow"),
        # Tanglish (Romanized Tamil)
        ("kalyanam video methuva romantic ah pannu", "ta-Latn", "wedding", "romantic", "slow"),
        # Kannada script
        ("ಪ್ರವಾಸ ವಿಡಿಯೋ ವೇಗವಾಗಿ ಮಾಸ್", "kn", "travel", "energetic", "fast"),
        # Malayalam script
        ("യാത്ര വീഡിയോ പതുക്കെ ശാന്തം", "ml", "travel", "calm", "slow"),
        # Marathi (Devanagari)
        ("लग्न व्हिडिओ हळू आणि भावनिक", "mr", "wedding", "emotional", "slow"),
        # Bengali script
        ("ভ্রমণ ভিডিও দ্রুত আর ফাটাফাটি", "bn", "travel", "energetic", "fast"),
        # Gujarati script
        ("વ્યાયામ વિડિયો ઝડપી અને ધમાકેદાર", "gu", "fitness", "energetic", "fast"),
        # Punjabi (Gurmukhi)
        ("ਵਿਆਹ ਦਾ ਵੀਡੀਓ ਬੱਲੇ ਤੇਜ਼", "pa", "wedding", "energetic", "fast"),
    ],
)
def test_indian_multilingual_prompt_extraction(
    prompt, expected_lang, expected_genre, expected_emotion, expected_pace
):
    langs = detect_languages(prompt)
    assert expected_lang in langs, f"Expected {expected_lang} in {langs} for '{prompt}'"

    norm = normalize(prompt)
    assert expected_lang in norm.detected_languages

    analysis = LexicalIntentExtractor().extract(prompt)
    assert analysis.genre.value.value == expected_genre, f"prompt={prompt}, norm={norm.text}"
    assert analysis.emotion.value.value == expected_emotion, f"prompt={prompt}, norm={norm.text}"
    assert analysis.pace.value.value == expected_pace, f"prompt={prompt}, norm={norm.text}"


def test_indian_code_mixed_mass_gym_and_travel_prompts():
    extractor = LexicalIntentExtractor()

    # Tenglish mass gym reel
    r1 = extractor.extract("vyayamam video chala mass veganga insta reel")
    assert r1.genre.value.value == "fitness"
    assert r1.emotion.value.value == "energetic"
    assert r1.pace.value.value == "fast"
    assert r1.target_platform.value.value == "instagram"

    # Hinglish cinematic travel
    r2 = extractor.extract("yatra vlog cinema style aur bahut tez cuts youtube")
    assert r2.genre.value.value == "travel"
    assert r2.pace.value.value == "fast"
    assert r2.target_platform.value.value == "youtube"
