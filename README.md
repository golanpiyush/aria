# ARIA — Adaptive Reasoning Intelligence Assistant

> A locally-hosted, LAN-accessible AI assistant with persistent memory, real-time streaming, voice I/O, Android integration, and a multi-role access control system — built from scratch as a 4th semester AIML mini-project.

---

## What It Is

ARIA is a full-stack AI assistant that runs entirely on local hardware with no cloud dependency for inference. It wraps a quantized LLaMA 3.1 8B model (via Ollama) with a FastAPI backend, real-time WebSocket streaming, a three-layer persistent memory system, and a Groq-powered quality inspector that intercepts and rewrites character-breaking responses before they reach the user.

Built by two students. Runs on a laptop. Handles concurrent web and Android clients simultaneously.

---

## Architecture

```
┌─────────────────────────────────────────────────────────┐
│                        Clients                          │
│         Web Browser            Android App              │
│    (WebSocket streaming)    (WebSocket + REST)          │
└──────────────┬───────────────────────┬──────────────────┘
               │                       │
               ▼                       ▼
┌─────────────────────────────────────────────────────────┐
│               FastAPI Backend  (main.py)                │
│  • Basic Auth middleware + Role-based access control    │
│  • WebSocket streaming with TTS sentence chunking       │
│  • Action tag parser → PC/phone/web command executor    │
│  • Session management + cross-user message relay        │
└──────────────┬───────────────────────┬──────────────────┘
               │                       │
       ┌───────▼──────┐     ┌──────────▼─────────┐
       │  Ollama LLM  │     │   Groq API (70B)    │
       │  LLaMA 3.1   │     │  Quality Inspector  │
       │  8B Instruct │     │  + Memory Classify  │
       │  (local)     │     │  (cloud fallback)   │
       └───────┬──────┘     └─────────────────────┘
               │
┌──────────────▼──────────────────────────────────────────┐
│                    Memory System                        │
│                                                         │
│  Layer 1: ChromaDB vector store  (semantic search)      │
│  Layer 2: SQLite facts DB        (structured facts)     │
│  Layer 3: Timeline               (permanent event log)  │
│                                                         │
│  + Autonomous memory manager (background classification)│
│  + Cross-user message relay  (async delivery)           │
│  + Evolution engine          (fact consolidation)       │
└─────────────────────────────────────────────────────────┘
```

---

## Technical Stack

| Layer | Technology |
|---|---|
| Language | Python 3.13 |
| Web framework | FastAPI + Uvicorn |
| Local LLM inference | Ollama (LLaMA 3.1 8B Q4_K_M) |
| Cloud LLM quality gate | Groq API (LLaMA 3 70B) |
| Vector memory | ChromaDB |
| Structured memory | SQLite |
| Real-time communication | WebSocket (native FastAPI) |
| Speech-to-text | OpenAI Whisper (local) |
| Text-to-speech | Edge TTS |
| Android integration | Custom WebSocket protocol |
| Remote access | Cloudflare Tunnel |
| Authentication | HTTP Basic Auth + role middleware |

---

## Key Features

### 1. Three-Layer Persistent Memory
- **Conversations** — semantic vector search over past interactions (ChromaDB)
- **Facts** — structured storage of preferences, names, events, corrections (SQLite)
- **Timeline** — permanent chronological record of life events per user

Memory is updated autonomously after every turn by a background LLM classifier. Corrections are detected via regex pattern matching and stored immediately without LLM involvement — achieving near-zero drop rate on critical updates.

### 2. Groq Quality Inspector
Every response from the local 8B model passes through a Groq-powered inspector before reaching the user. It:
- Detects character-breaking phrases ("I'm an AI language model", "I don't have feelings")
- Catches hallucinated action tags fired without user intent
- Rewrites bad responses in-character using a 70B model
- Falls back gracefully if Groq is unavailable

### 3. Real-Time Action Execution
ARIA embeds structured action tags in responses:
```
[ACTION:{"cmd":"screenshot"}]
[ACTION:{"cmd":"play_music","query":"Tum Hi Ho"}]
[ACTION:{"cmd":"web_search","query":"weather Bhilai"}]
[ACTION:{"cmd":"run_code","code":"print('hello')"}]
```
The backend parses, executes (screenshot, sysinfo, web search, YouTube Music, app launch, clipboard, Python sandbox), and streams results back within the same response turn.

### 4. Role-Based Access Control
Four roles with distinct capability sets:

| Role | Memory | PC Control | Phone | Eval Logging |
|---|---|---|---|---|
| `builder` | Full R/W | All commands | Yes | No |
| `qa` | Full R/W | All commands | Yes | Auto-on |
| `evaluator` | Session only | Screenshot + sysinfo | No | No |
| `guest` | None | None | No | No |

### 5. Android Integration
Full bidirectional WebSocket protocol with Android companion app:
- Open any app by name (fuzzy package resolution with fallback candidates)
- Make calls, send SMS, set alarms
- Read battery level and messages
- Real-time session pairing via 4-character code

### 6. QA Eval Logger
When the QA user is active, every conversation turn is automatically written to a timestamped log file. Turns matching eval patterns ("section 04", "expected", "PASS/FAIL") are flagged `[QA TURN]`. Full log history accessible via REST API.

### 7. Cross-User Messaging
Users can ask ARIA to relay messages to other users:
> *"Tell Piyush the proxy is broken again"*

ARIA stores the message and delivers it naturally on the recipient's next connection — woven into conversation, not announced mechanically. Urgent messages are prioritised and delivered first.

---

## Problems Solved

**Problem:** Local 8B model returns non-JSON ~80% of the time when classifying memory operations, causing facts to silently drop.

**Solution:** Multi-layer fix — strict JSON-only prompt prefix, truncated input to reduce token pressure, Ollama `format:json` flag, silent retry with minimal prompt, Groq 70B fallback for important turns. Drop rate reduced to **~5–8%**.

---

**Problem:** Small model breaks character on identity questions — outputs "I'm a language model designed to assist."

**Solution:** Groq inspector maintains an `OBVIOUS_FAILS` list of character-breaking phrases. Any match triggers a full rewrite via 70B model with correct character context. Character breaks in production: **~0%**.

---

**Problem:** Play music action fires when a song is merely mentioned in conversation, not explicitly requested.

**Solution:** `_action_makes_sense()` filter validates that the user message contains trigger-intent vocabulary before allowing action execution. Hallucinated actions in production: **~0%**.

---

## Project Stats

| Metric | Value |
|---|---|
| Python files | 15+ |
| Lines of code | ~4,500 |
| Memory layers | 3 |
| REST + WebSocket endpoints | 35+ |
| Supported action commands | 18 |
| LLM models used | 2 (local 8B + cloud 70B) |
| Build time | ~6 weeks |
| Hardware | Student laptop, 16GB RAM |

---

## What I Built (Piyush Golan)

- FastAPI backend architecture and all server infrastructure
- WebSocket streaming pipeline with real-time TTS sentence chunking
- Action tag system — parser, regex resolver, async executor
- Groq quality inspector — intercept, detect, rewrite pipeline
- Three-layer memory system design and implementation
- Autonomous memory manager with JSON classification, retry logic, and fast-path bypasses
- Role-based access control layer — middleware, roles.py, capability matrix
- Android WebSocket protocol and command routing (open app, call, SMS, alarm, battery)
- Cross-user message relay with urgency detection and natural delivery
- QA eval session auto-logger
- Public demo endpoint (stateless, session-only, no memory access)
- Cloudflare tunnel integration and LAN deployment

---

## Running It

```bash
pip install -r requirements.txt

# Start — launches proxy + main server
python App.py

# Web UI       → http://localhost:8000
# Public demo  → http://localhost:8000/public/demo
# Health check → http://localhost:8000/health
# Eval logs    → http://localhost:8000/eval/logs
```

Requires Ollama running locally with `llama3.1:8b-instruct-q4_K_M` pulled.
Groq API key optional — system degrades gracefully without it.

---

## Repository

**GitHub:** [github.com/golanpiyush/aria](https://github.com/golanpiyush/aria)

---

*AIML Dept · Shri Shankaracharya Technical Campus, Bhilai · 4th Semester · 2025–26*
*Piyush Golan (Roll 55) · Soniya Singh (Roll 48)*
