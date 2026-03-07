"""
ARIA Voice Engine
- Text → Speech: Edge TTS (Microsoft neural voices, free, no API key)
- Speech → Text: faster-whisper (runs on your RTX 4050)
"""

import asyncio
import json
from pathlib import Path
import edge_tts
import io
import base64
import tempfile
import os
import re as _re_tts
import re
# ARIA's voice — en-US-AriaNeural fits the personality perfectly
ARIA_VOICE = "en-US-JennyNeural"
ARIA_VOICE_RATE = "+5%"    # Slightly faster
ARIA_VOICE_PITCH = "+0Hz"  # Natural pitch

VOICE_SETTINGS_FILE = Path(__file__).parent / "aria_settings.json"
DEFAULT_VOICE_SETTINGS = {
    "voice_id":    "en-US-JennyNeural",
    "voice_rate":  "+5%",
    "voice_pitch": "+0Hz",
    "voice_volume": "+0%",
}

def load_voice_settings() -> dict:
    try:
        if Path(VOICE_SETTINGS_FILE).exists():
            with open(VOICE_SETTINGS_FILE) as f:
                s = json.load(f)
            return {**DEFAULT_VOICE_SETTINGS, **{k: s[k] for k in DEFAULT_VOICE_SETTINGS if k in s}}
    except Exception:
        pass
    return DEFAULT_VOICE_SETTINGS.copy()


async def text_to_speech_base64(text: str, voice_override: dict = None) -> str:
    try:
        vs = voice_override or load_voice_settings()
        if not vs or "voice_id" not in vs:
            return ""

        clean_text = text.strip()

        # Strip ARIA prefix
        if clean_text.lower().startswith("aria:"):
            clean_text = clean_text[5:].strip()

        # Normalize unicode punctuation
        clean_text = (
            clean_text
            .replace('\u2019', "'")
            .replace('\u2018', "'")
            .replace('\u201c', '"')
            .replace('\u201d', '"')
            .replace('\u2013', '-')
            .replace('\u2014', '-')
            .replace('\u2026', '...')
        )

        # Remove markdown chars
        clean_text = re.sub(r'[*#`_]', '', clean_text)

        # Remove stage/action text
        clean_text = re.sub(r'\[.*?\]', '', clean_text)
        clean_text = re.sub(r'\(.*?\)', '', clean_text)

        # Normalize whitespace
        clean_text = re.sub(r'\s+', ' ', clean_text).strip()

        # Hard guards
        stripped = clean_text.strip(" .,!?;:-–—()[]{}\"'\n\t")

        if not stripped or len(stripped) < 3:
            return ""

        if not any(c.isalpha() for c in stripped):
            return ""

        words = [w for w in stripped.split() if any(c.isalpha() for c in w)]
        if not words:
            return ""

        # Edge TTS limit
        if len(clean_text) > 500:
            clean_text = clean_text[:500].rsplit(".", 1)[0]

        communicate = edge_tts.Communicate(
            clean_text,
            vs["voice_id"],
            rate=vs["voice_rate"],
            pitch=vs["voice_pitch"],
            volume=vs.get("voice_volume", "+0%"),
        )

        audio_buffer = io.BytesIO()

        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                audio_buffer.write(chunk["data"])

        audio_bytes = audio_buffer.getvalue()

        if not audio_bytes:
            print(f"[Voice] Empty audio for: {clean_text[:40]}")
            return ""

        return base64.b64encode(audio_bytes).decode("utf-8")

    except Exception as e:
        print(f"[Voice] TTS error on '{text[:40]}': {e}")
        return ""

async def text_to_speech_file(text: str, output_path: str) -> bool:
    """Save TTS to a file (used by CLI)."""
    try:
        clean_text = text.strip()
        if clean_text.lower().startswith("aria:"):
            clean_text = clean_text[5:].strip()
        clean_text = clean_text.replace("*", "").replace("#", "").replace("`", "").replace("_", "")
        communicate = edge_tts.Communicate(clean_text, ARIA_VOICE, rate=ARIA_VOICE_RATE)
        await communicate.save(output_path)
        return True
    except Exception as e:
        print(f"[Voice] TTS file error: {e}")
        return False


# ─── Speech to Text (Whisper) ────────────────────────────────────────────────

_whisper_model = None

def get_whisper_model():
    """Lazy-load Whisper model (loads once, reuses)."""
    global _whisper_model
    if _whisper_model is None:
        try:
            from faster_whisper import WhisperModel
            print("[Voice] Loading Whisper model (first time takes ~30s)...")
            # Use 'base' for speed on RTX 4050 — accurate enough for chat
            _whisper_model = WhisperModel("base", device="cuda", compute_type="float16")
            print("[Voice] Whisper model loaded on GPU ✓")
        except Exception as e:
            print(f"[Voice] GPU Whisper failed, falling back to CPU: {e}")
            from faster_whisper import WhisperModel
            _whisper_model = WhisperModel("base", device="cpu", compute_type="int8")
    return _whisper_model


def transcribe_audio(audio_bytes: bytes) -> str:
    """
    Transcribe audio bytes to text using Whisper.
    Audio should be WAV/WebM format from browser microphone.
    """
    try:
        model = get_whisper_model()

        # Write to temp file (Whisper needs a file path)
        with tempfile.NamedTemporaryFile(suffix=".webm", delete=False) as tmp:
            tmp.write(audio_bytes)
            tmp_path = tmp.name

        try:
            segments, info = model.transcribe(
                tmp_path,
                language="en",
                beam_size=5,
                vad_filter=True,  # Remove silence
                vad_parameters={"min_silence_duration_ms": 500}
            )
            transcript = " ".join(seg.text.strip() for seg in segments)
            return transcript.strip()
        finally:
            os.unlink(tmp_path)

    except Exception as e:
        print(f"[Voice] STT error: {e}")
        return ""


def list_available_voices() -> list:
    """Return some good voice options."""
    return [
        {"id": "en-US-AriaNeural", "name": "Aria (Default)", "gender": "Female"},
        {"id": "en-US-GuyNeural", "name": "Guy", "gender": "Male"},
        {"id": "en-US-JennyNeural", "name": "Jenny", "gender": "Female"},
        {"id": "en-GB-SoniaNeural", "name": "Sonia (British)", "gender": "Female"},
        {"id": "en-IN-NeerjaNeural", "name": "Neerja (Indian)", "gender": "Female"},
    ]