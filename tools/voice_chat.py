"""
ARIA Voice Chat — Continuous Conversation Mode
===============================================
Pure Groq (fast) + Edge TTS + Whisper STT
- User speaks → 2s silence detection → Groq responds → Edge TTS speaks
- Continuous loop until user says "quit" / "exit" / "stop voice chat"
- Full ARIA personality + memory injected
- Streams TTS as Groq tokens arrive for minimum latency
"""
import os
import time
from dotenv import load_dotenv

load_dotenv(dotenv_path=os.path.join(os.path.dirname(__file__), ".env"))
import asyncio
import base64
import io
import json
import re
import wave
from datetime import datetime, timezone
from pathlib import Path

import httpx
import numpy as np
import pyaudio

from tools.voice import text_to_speech_base64, load_voice_settings
from personality import build_prompt, get_current_settings
from memory import (
    retrieve_relevant_memory,
    retrieve_relevant_facts,
    get_pending_messages,
    mark_messages_delivered,
    save_conversation,
)
from tools.web_tools import get_datetime_context

# ─── Config ───────────────────────────────────────────────────────────────────

GROQ_ENDPOINT       = "https://api.groq.com/openai/v1/chat/completions"
GROQ_MODEL          = "llama-3.3-70b-versatile"
GROQ_MODEL_FAST     = "llama-3.1-8b-instant"
GROQ_MODEL_FALLBACK = "mixtral-8x7b-32768"

SAMPLE_RATE        = 16000
CHANNELS           = 1
CHUNK              = 1024
SILENCE_THRESHOLD  = 100
SILENCE_DURATION   = 2.0
MIN_SPEECH_CHUNKS  = 8
MAX_RECORD_SECS    = 30
FORMAT             = pyaudio.paInt16

QUIT_PHRASES = {
    "quit", "exit", "stop", "goodbye", "bye",
    "stop voice chat", "exit voice chat", "end voice chat",
    "quit voice chat", "stop talking", "that's all",
}

# ─── Message trimming — FIXED ─────────────────────────────────────────────────
#
# OLD approach: truncate ENTIRE system prompt to 1500 chars.
# This destroyed CORE_RULES, memory context, device status, everything.
#
# NEW approach: keep system messages intact (they carry personality + memory).
# Only trim the conversation HISTORY to control context length.
# The voice brevity note is appended AFTER trimming so it always survives.

def _trim_messages(msgs: list, max_turns: int = 6) -> list:
    """
    Trim conversation history while preserving ALL system messages intact.

    System messages contain CORE_RULES, memory context, device status,
    identity rules — truncating them to 1500 chars was the main reason
    voice mode was dumber than chat.

    Only the user/assistant history is trimmed.
    """
    system_msgs = [m for m in msgs if m["role"] == "system"]
    other_msgs  = [m for m in msgs if m["role"] != "system"]

    # Keep the last N turns of actual conversation
    # Don't include the final user message in trim count — it's always kept
    if other_msgs and other_msgs[-1]["role"] == "user":
        last_user = [other_msgs[-1]]
        history   = other_msgs[:-1]
    else:
        last_user = []
        history   = other_msgs

    trimmed = history[-(max_turns * 2):]
    return system_msgs + trimmed + last_user


# ─── Groq streaming caller ────────────────────────────────────────────────────

async def _call_groq_stream(messages: list, api_key: str):
    load_dotenv(dotenv_path=os.path.join(os.path.dirname(__file__), "..", ".env"))

    key_pool = []
    for name in ("GROQ_API_KEY", "GROQ_API_KEY_FALLBACK"):
        v = os.environ.get(name, "").strip()
        if v and v not in key_pool:
            key_pool.append(v)
    for i in range(2, 10):
        v = os.environ.get(f"GROQ_API_KEY_{i}", "").strip()
        if v and v not in key_pool:
            key_pool.append(v)

    print(f"[Groq] Loaded {len(key_pool)} API key(s)")

    models_to_try = [GROQ_MODEL, GROQ_MODEL_FAST, GROQ_MODEL_FALLBACK]
    last_error    = None

    for model in models_to_try:
        # 8b gets fewer turns — less context capacity
        max_turns        = 3 if "8b" in model or "instant" in model else 6
        trimmed_messages = _trim_messages(messages, max_turns)

        for key_idx, key in enumerate(key_pool):
            try:
                short_model = model.split("-")[0] + "-" + model.split("-")[-1]
                print(f"[VoiceChat] Trying {short_model} key ...{key[-6:]}")

                async with httpx.AsyncClient(timeout=45.0) as client:
                    async with client.stream(
                        "POST",
                        GROQ_ENDPOINT,
                        json={
                            "model":       model,
                            "messages":    trimmed_messages,
                            "max_tokens":  450,       # was 300 — gave clipped responses
                            "temperature": 0.55,
                            "stream":      True,
                        },
                        headers={
                            "Authorization": f"Bearer {key}",
                            "Content-Type":  "application/json",
                        }
                    ) as response:

                        if response.status_code == 429:
                            body = await response.aread()
                            retry_after = 5
                            try:
                                err = json.loads(body)
                                msg = err.get("error", {}).get("message", "")
                                m = re.search(r'try again in ([\d.]+)s', msg)
                                if m:
                                    retry_after = float(m.group(1)) + 0.5
                            except Exception:
                                pass
                            print(f"[VoiceChat] 429 on {short_model} key ...{key[-6:]} — wait {retry_after:.1f}s")
                            last_error = "429"
                            if key_idx < len(key_pool) - 1:
                                await asyncio.sleep(retry_after)
                            continue

                        if response.status_code == 413:
                            await response.aread()
                            print(f"[VoiceChat] 413 on {short_model} — next model")
                            last_error = "413"
                            break

                        if response.status_code == 400:
                            await response.aread()
                            print(f"[VoiceChat] 400 on {short_model} — skipping")
                            last_error = "400"
                            break

                        if response.status_code != 200:
                            body = await response.aread()
                            print(f"[VoiceChat] {response.status_code} on {short_model}: {body[:100]}")
                            last_error = str(response.status_code)
                            break

                        print(f"[VoiceChat] Streaming from {short_model}")
                        async for line in response.aiter_lines():
                            if not line.startswith("data: "):
                                continue
                            data = line[6:]
                            if data.strip() == "[DONE]":
                                return
                            try:
                                chunk = json.loads(data)
                                delta = chunk["choices"][0]["delta"].get("content", "")
                                if delta:
                                    yield delta
                            except Exception:
                                continue
                        return

            except httpx.TimeoutException:
                print(f"[VoiceChat] Timeout on {short_model} key ...{key[-6:]}")
                last_error = "timeout"
                continue
            except Exception as e:
                print(f"[VoiceChat] Exception on {short_model}: {e}")
                last_error = str(e)
                continue

    raise Exception(f"All Groq models/keys failed. Last: {last_error}")


# ─── Audio capture ────────────────────────────────────────────────────────────

def _rms(data: bytes) -> float:
    try:
        samples = np.frombuffer(data, dtype=np.int16).astype(np.float32)
        return float(np.sqrt(np.mean(samples ** 2)))
    except Exception:
        return 0.0


def record_until_silence(
    silence_threshold: float = SILENCE_THRESHOLD,
    silence_duration:  float = SILENCE_DURATION,
    max_seconds:       float = MAX_RECORD_SECS,
) -> bytes | None:
    pa = pyaudio.PyAudio()
    stream = pa.open(
        format=FORMAT,
        channels=CHANNELS,
        rate=SAMPLE_RATE,
        input=True,
        frames_per_buffer=CHUNK,
    )

    frames         = []
    silent_chunks  = 0
    speech_chunks  = 0
    speaking       = False
    silence_limit  = int(silence_duration * SAMPLE_RATE / CHUNK)
    max_chunks     = int(max_seconds * SAMPLE_RATE / CHUNK)
    total_chunks   = 0

    ambient_samples = []
    for _ in range(int(0.3 * SAMPLE_RATE / CHUNK)):
        try:
            data = stream.read(CHUNK, exception_on_overflow=False)
            ambient_samples.append(_rms(data))
        except Exception:
            break

    if ambient_samples:
        ambient_rms       = sum(ambient_samples) / len(ambient_samples)
        dynamic_threshold = max(ambient_rms * 2.5, 80)
        print(f"[VoiceChat] Ambient RMS: {ambient_rms:.1f} → threshold: {dynamic_threshold:.1f}")
    else:
        dynamic_threshold = silence_threshold

    print("[VoiceChat] Listening... (speak now)")

    try:
        while total_chunks < max_chunks:
            try:
                data = stream.read(CHUNK, exception_on_overflow=False)
            except Exception:
                break

            frames.append(data)
            total_chunks += 1
            rms = _rms(data)

            if rms > dynamic_threshold:
                speaking      = True
                speech_chunks += 1
                silent_chunks  = 0
            elif speaking:
                silent_chunks += 1
                if silent_chunks >= silence_limit:
                    if speech_chunks >= MIN_SPEECH_CHUNKS:
                        print(f"[VoiceChat] Silence detected — processing ({speech_chunks} speech chunks)")
                        break
                    else:
                        print(f"[VoiceChat] Ignored noise burst ({speech_chunks} chunks)")
                        speaking      = False
                        speech_chunks = 0
                        silent_chunks = 0
                        frames        = []

    finally:
        stream.stop_stream()
        stream.close()
        pa.terminate()

    if not speaking or speech_chunks < MIN_SPEECH_CHUNKS:
        return None

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(CHANNELS)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(b"".join(frames))
    return buf.getvalue()


# ─── STT ──────────────────────────────────────────────────────────────────────

async def transcribe_with_groq(audio_bytes: bytes, api_key: str) -> str:
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.post(
                "https://api.groq.com/openai/v1/audio/transcriptions",
                headers={"Authorization": f"Bearer {api_key}"},
                files={"file": ("audio.wav", audio_bytes, "audio/wav")},
                data={"model": "whisper-large-v3-turbo", "language": "en"},
            )
            if response.status_code == 200:
                return response.json().get("text", "").strip()
            print(f"[VoiceChat] Groq STT error: {response.status_code}")
    except Exception as e:
        print(f"[VoiceChat] STT exception: {e}")

    try:
        from tools.voice import transcribe_audio
        return await asyncio.to_thread(transcribe_audio, audio_bytes)
    except Exception as e:
        print(f"[VoiceChat] Local STT fallback failed: {e}")
        return ""


# ─── TTS playback ─────────────────────────────────────────────────────────────

async def speak(text: str, ws=None):
    if not text.strip():
        return

    text = re.sub(r'<think>.*?</think>', '', text, flags=re.DOTALL).strip()
    text = re.sub(r'\[ACTION:\{.*?\}\]', '', text, flags=re.DOTALL).strip()
    text = re.sub(r'\[PHONE:\{.*?\}\]',  '', text, flags=re.DOTALL).strip()
    text = text.strip()

    if not text or len(text) < 3:
        return

    audio_b64 = await text_to_speech_base64(text)
    if not audio_b64:
        print(f"[VoiceChat] TTS empty for: {text[:40]}")
        return

    if ws:
        try:
            from starlette.websockets import WebSocketState
            if ws.client_state == WebSocketState.CONNECTED:
                await ws.send_text(json.dumps({
                    "type": "audio",
                    "data": audio_b64
                }))
        except Exception as e:
            print(f"[VoiceChat] Audio send error: {e}")


# ─── Sentence splitter for streaming TTS ─────────────────────────────────────

_SENTENCE_END = re.compile(r'(?<=[.!?])\s+')

def _split_sentences(text: str) -> tuple[list[str], str]:
    parts = _SENTENCE_END.split(text)
    if len(parts) <= 1:
        return [], text
    return parts[:-1], parts[-1]


# ─── Build ARIA messages ──────────────────────────────────────────────────────

def _build_messages(
    user_message: str,
    history:      list,
    username:     str,
    role:         str,
    session_id:   str,
) -> tuple[list, list]:
    """
    Build full ARIA prompt with memory + personality for Groq.

    IMPORTANT: The voice brevity note is appended to the LAST system message
    AFTER build_prompt() runs — so it is never truncated by _trim_messages().
    _trim_messages() only trims user/assistant turns, never system messages.
    """
    conv_memory = retrieve_relevant_memory(user_message, username=username)
    known_facts = retrieve_relevant_facts(user_message, username=username)

    memory_context = ""
    if known_facts:
        memory_context += f"{known_facts}\n\n"
    if conv_memory:
        memory_context += f"RELEVANT PAST CONVERSATIONS:\n{conv_memory}"
    memory_context = memory_context.strip()

    # Filter music mentions from memory context (same as chat stream)
    if re.search(r'\b(play|song|music|track|album|artist)\b', user_message, re.I):
        filtered = [
            line for line in memory_context.splitlines()
            if not re.search(r'\b(play|played|playing|song|music|track)\b', line, re.I)
        ]
        memory_context = "\n".join(filtered).strip()

    pending_msgs = get_pending_messages(username)

    dt_ctx = f"[CURRENT DATETIME: {get_datetime_context()}]"

    messages = build_prompt(
        f"{dt_ctx}\n[CLIENT: VOICE CHAT] {user_message}",
        memory_context,
        history,
        username=username,
        pending_msgs=pending_msgs if pending_msgs else None,
        role=role,
        session_id=session_id,
    )

    # ── Voice brevity note — appended AFTER build_prompt, to the last system msg ──
    # This way _trim_messages() never touches it (system msgs are never trimmed).
    # Previously this was appended before trimming, so with the old 1500-char
    # truncation, the note survived but everything above it was cut.
    for i in range(len(messages) - 1, -1, -1):
        if messages[i]["role"] == "system":
            messages[i] = {
                **messages[i],
                "content": messages[i]["content"] + (
                    "\n\n[VOICE CHAT MODE — CRITICAL]\n"
                    "You are speaking aloud. Keep EVERY response under 3 sentences.\n"
                    "No lists. No bullet points. No long explanations.\n"
                    "If asked something complex, give the short version.\n"
                    "Natural, conversational, brief. You are in a real-time voice call.\n"
                    "[END VOICE MODE]"
                )
            }
            break

    return messages, pending_msgs


# ─── Quality check — same inspector as chat stream ────────────────────────────

async def _inspect_voice_reply(
    messages: list,
    raw_reply: str,
    username: str,
) -> str:
    """
    Run the same proxy inspector used in chat stream.
    Voice was bypassing this entirely — that's why it sounded dumber.
    """
    try:
        from proxy import inspect_and_fix
        fixed = await inspect_and_fix(messages, raw_reply, username)
        if fixed != raw_reply:
            print(f"[VoiceChat] Inspector rewrote response")
        return fixed
    except Exception as e:
        print(f"[VoiceChat] Inspector unavailable: {e} — using raw reply")
        return raw_reply


# ─── Main Voice Chat Loop ─────────────────────────────────────────────────────

async def run_voice_chat(
    session_id:    str,
    username:      str           = "unknown",
    role:          str           = "guest",
    api_key:       str           = None,
    ws                           = None,
    interrupted:   asyncio.Event = None,
    on_user_text:  callable      = None,
    on_aria_token: callable      = None,
    on_aria_done:  callable      = None,
    on_status:     callable      = None,
):
    load_dotenv(dotenv_path=os.path.join(os.path.dirname(__file__), "..", ".env"))

    if not api_key:
        for key_name in ("GROQ_API_KEY", "GROQ_API_KEY_FALLBACK", "GROQ_API_KEY_FALLBACK_2"):
            api_key = os.environ.get(key_name, "").strip()
            if api_key:
                print(f"[VoiceChat] Using key from {key_name}")
                break

    if not api_key:
        try:
            from reasoning import GroqKeyManager
            _km = GroqKeyManager()
            api_key = _km.get_available_key()
        except Exception as e:
            print(f"[VoiceChat] GroqKeyManager fallback failed: {e}")

    if not api_key:
        raise ValueError("No Groq API key found.")

    key_pool = []
    for k in ("GROQ_API_KEY", "GROQ_API_KEY_FALLBACK", "GROQ_API_KEY_FALLBACK_2"):
        v = os.environ.get(k, "").strip()
        if v and v not in key_pool:
            key_pool.append(v)
    if not key_pool:
        key_pool = [api_key]

    history = []

    def _status(s: str):
        print(f"[VoiceChat] {s}")
        if on_status:
            asyncio.create_task(on_status(s))

    async def _send_audio(text: str):
        await speak(text, ws=ws)

    tts_queue: asyncio.Queue = asyncio.Queue()
    tts_worker_running = True

    async def _tts_worker():
        while tts_worker_running:
            try:
                text = await asyncio.wait_for(tts_queue.get(), timeout=0.5)
                if text is None:
                    tts_queue.task_done()
                    break
                if interrupted and interrupted.is_set():
                    print("[VoiceChat] TTS interrupted — skipping chunk")
                    tts_queue.task_done()
                    continue
                await _send_audio(text)
                tts_queue.task_done()
            except asyncio.TimeoutError:
                continue
            except Exception as e:
                print(f"[VoiceChat] TTS worker error: {e}")
                try:
                    tts_queue.task_done()
                except Exception:
                    pass

    tts_worker_task = asyncio.create_task(_tts_worker())

    async def _queue_tts(text: str):
        text = text.strip()
        if len(text) > 3:
            await tts_queue.put(text)

    async def _flush_queue():
        await tts_queue.join()

    async def _clear_queue():
        while not tts_queue.empty():
            try:
                tts_queue.get_nowait()
                tts_queue.task_done()
            except Exception:
                break

    _status("listening")
    print("[VoiceChat] Voice chat started. Say 'quit' or 'exit' to end.\n")

    try:
        while True:
            if interrupted:
                interrupted.clear()

            # ── 1. Record ─────────────────────────────────────────────────
            audio_bytes = await asyncio.to_thread(record_until_silence)
            if audio_bytes is None:
                _status("listening")
                continue

            # ── 2. Transcribe ─────────────────────────────────────────────
            _status("transcribing")
            user_text = await transcribe_with_groq(audio_bytes, key_pool[0])
            if not user_text or not user_text.strip():
                _status("listening")
                continue

            user_text = user_text.strip()
            print(f"[VoiceChat] You: {user_text}")

            if on_user_text:
                asyncio.create_task(on_user_text(user_text))

            await _clear_queue()

            # ── 3. Quit check ─────────────────────────────────────────────
            if any(q in user_text.lower() for q in QUIT_PHRASES):
                _status("ending")
                await _queue_tts("Alright, closing voice chat.")
                await _flush_queue()
                if on_aria_done:
                    asyncio.create_task(on_aria_done("Voice chat ended."))
                break

            # ── 4. Build prompt ───────────────────────────────────────────
            _status("thinking")
            messages, pending_msgs = await asyncio.to_thread(
                _build_messages, user_text, history, username, role, session_id
            )

            # ── 5. Stream Groq + queue TTS ────────────────────────────────
            full_reply = ""
            tts_buffer = ""
            tts_sent   = 0
            in_think   = False

            try:
                async for token in _call_groq_stream(messages, key_pool[0]):
                    full_reply += token

                    if on_aria_token:
                        asyncio.create_task(on_aria_token(token))

                    if "<think>" in full_reply[max(0, len(full_reply)-20):]:
                        in_think = True
                    if "</think>" in full_reply[max(0, len(full_reply)-20):]:
                        in_think = False
                    if in_think:
                        continue

                    clean_so_far = re.sub(r'<think>.*?</think>', '', full_reply, flags=re.DOTALL)
                    clean_so_far = re.sub(r'\[ACTION:\{.*?\}\]', '', clean_so_far, flags=re.DOTALL)
                    clean_so_far = re.sub(r'\[PHONE:\{.*?\}\]',  '', clean_so_far, flags=re.DOTALL)
                    clean_so_far = clean_so_far.strip()

                    new_content = clean_so_far[tts_sent:]
                    if not new_content:
                        continue

                    tts_buffer += new_content
                    tts_buffer  = re.sub(r'#[A-Z_]+\b', '', tts_buffer).strip()
                    tts_sent   += len(new_content)

                    sentences, tts_buffer = _split_sentences(tts_buffer)
                    for sentence in sentences:
                        sentence = sentence.strip()
                        if len(sentence) > 3:
                            print(f"[VoiceChat] Queuing TTS: '{sentence[:50]}'")
                            await _queue_tts(sentence)

            except Exception as e:
                print(f"[VoiceChat] Groq stream error: {e}")
                await _clear_queue()
                await _queue_tts("Something went wrong on my end. Try again.")
                await _flush_queue()
                _status("listening")
                continue

            # Flush remaining buffer
            final_chunk = tts_buffer.strip()
            if len(final_chunk) > 3:
                await _queue_tts(final_chunk)

            # ── 6. Inspector pass on full collected reply ─────────────────
            # Run AFTER streaming so TTS isn't blocked, but BEFORE saving to
            # history so the corrected version is what gets remembered.
            clean_reply = re.sub(r'<think>.*?</think>', '', full_reply, flags=re.DOTALL).strip()
            clean_reply = re.sub(r'\[ACTION:\{.*?\}\]',  '', clean_reply, flags=re.DOTALL).strip()
            clean_reply = re.sub(r'\[PHONE:\{.*?\}\]',   '', clean_reply, flags=re.DOTALL).strip()
            clean_reply = re.sub(r'#[A-Z_]+\b',          '', clean_reply).strip()

            # Inspector runs async alongside TTS playback — free performance
            inspect_task = asyncio.create_task(
                _inspect_voice_reply(messages, clean_reply, username)
            )

            await _flush_queue()

            # Get inspector result (usually done by the time TTS finishes)
            try:
                clean_reply = await asyncio.wait_for(inspect_task, timeout=5.0)
            except Exception:
                pass  # keep original if inspector times out

            print(f"[VoiceChat] ARIA: {clean_reply}")

            if on_aria_done:
                asyncio.create_task(on_aria_done(clean_reply))

            # ── 7. History + memory ───────────────────────────────────────
            history.append({"role": "user",      "content": user_text})
            history.append({"role": "assistant", "content": clean_reply})
            if len(history) > 14:
                history = history[-14:]

            if pending_msgs:
                pending_ids = [m["id"] for m in pending_msgs]
                if len(clean_reply) > 40:
                    try:
                        await asyncio.to_thread(mark_messages_delivered, pending_ids)
                    except Exception as e:
                        print(f"[VoiceChat] mark_delivered error: {e}")

            asyncio.create_task(asyncio.to_thread(
                save_conversation, user_text, clean_reply, session_id, username
            ))

            try:
                from memory.memory_manager import autonomous_memory_update
                asyncio.create_task(
                    autonomous_memory_update(user_text, clean_reply, session_id, username)
                )
            except Exception as e:
                print(f"[VoiceChat] memory update error: {e}")

            _status("listening")

    finally:
        tts_worker_running = False
        await _clear_queue()
        await tts_queue.put(None)
        try:
            await asyncio.wait_for(tts_worker_task, timeout=2.0)
        except Exception:
            tts_worker_task.cancel()
        print("[VoiceChat] Voice chat ended cleanly.")