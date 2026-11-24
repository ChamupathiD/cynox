# CYNOX — Plan

The name is pronounced "SAI-nox" (sounds like "sigh-knocks").

A voice-first, female-voiced assistant for macOS (MacBook Air M4, 16 GB) that controls the Mac, manages calendar and email, and sends WhatsApp and Telegram messages, built on free APIs.

---

## 1. What already exists (Nov 2026)

| Project | What it does | What we take from it |
|---|---|---|
| bertrandmbanwi/Jarvis | Python + Next.js + Three.js. 109+ tools, browser automation, desktop overlay, hotkey and "Hey JARVIS" wake word | A large tool catalogue and an overlay UI |
| ashwinsingh2007/J.A.R.V.I.S | macOS 14+. Wake word, local STT, Kokoro TTS, memory, reminders, briefings. Runs on Claude Code, Claude API, Gemini or Ollama | Brain backends you can swap, daily briefings |
| ethanplusai/jarvis (and its forks) | Voice-first macOS assistant that uses Claude Code as the "hands" | Handing hard tasks to a coding agent |
| Mann473/jarvis-ai-assistant | Fully local: openWakeWord + Ollama, no paid APIs | Offline wake word, offline mode |
| kwindla/macos-local-voice-agents (Pipecat) | Local voice-to-voice on M-series Macs in under 800 ms (MLX Whisper + Kokoro + small LLM) | The offline voice fallback |
| Commercial (Siri + Apple Intelligence, Raycast AI, Highlight, Gemini on Mac) | Polished UI, but can only touch a few apps | UX ideas: overlay, hotkey, screen context |

**Features these projects share:** wake word or hotkey, streaming voice, opening and controlling apps, web search, reminders and timers, memory, daily briefings, screen understanding, and handing off to a coding agent.
**What most of them lack, and where CYNOX can stand out:** solid messaging (WhatsApp and Telegram), a confirmation step before sending anything, and a proper permission and safety model.

---

## 2. Architecture

```
 ┌──────────── Menu-bar app + orb overlay (SwiftUI, or Python rumps first) ────────────┐
 │  hotkey ⌥Space / wake word "Hey Cynox" (openWakeWord, local)                        │
 └──────────────────────────────┬───────────────────────────────────────────────────────┘
                                │ mic audio
                ┌───────────────▼────────────────┐
                │  VOICE LAYER (pluggable)        │
                │  A) Gemini Live native audio    │  ← default (free tier)
                │  B) Pipecat local: MLX-Whisper  │  ← offline / private fallback
                │     + Kokoro "af_heart" + Qwen  │
                └───────────────┬────────────────┘
                                │ function calls
                ┌───────────────▼────────────────┐
                │  CYNOX CORE (Python, asyncio)  │
                │  tool router · confirm gate ·   │
                │  memory (SQLite + sqlite-vec) · │
                │  audit log · scheduler          │
                └──┬──────┬──────┬──────┬──────┬─┘
                   │      │      │      │      │   each one is an MCP server, so Claude Code can use it too
               mac-ctl  calendar gmail telegram whatsapp   + "deep task" → Gemini Flash API / `claude -p`
```

**Key design choices**
1. **Every capability is a small MCP server.** Gemini Live calls it through a bridge in the core, and the same servers plug straight into Claude Code or Claude Desktop. Build once, use everywhere.
2. **Two speeds of thinking.** Gemini Live handles conversation and simple tool calls (fast). Multi-step jobs ("clean up my Downloads and email Kasun the PDFs") go to a deep-task agent: Gemini Flash API on the free tier, or `claude -p` headless on your Claude plan. The deep-task agent reports back through Cynox's voice.
3. **Confirmation gate.** Any tool marked `side_effect: external` (send email, send message, delete, accept invite) makes Cynox read the action back ("Send 'running late' to Amma on WhatsApp?") and wait for "yes". This is not optional.

---

## 3. Voice — Gemini Live vs alternatives

| Option | Cost | Latency | Female voice | Notes |
|---|---|---|---|---|
| **Gemini Live native audio** (AI Studio key) | Free tier | ~300–600 ms | Kore, Aoede, Leda, Zephyr… | Function calling, interruption, affective dialog. Audio-only sessions are capped at about 15 min, so turn on **context-window compression + session resumption**. ⚠️ Google may use free-tier data to improve its products, which matters when Cynox reads your email and chats. |
| Pipecat local (MLX-Whisper + Kokoro + Qwen3-8B/Gemma via MLX) | Free, offline | ~0.8–1.5 s on M4 | Kokoro `af_heart`, `af_bella` | Private. Fits in 16 GB with a ~4–8B model at 4-bit. Weaker at tool calling than Gemini. |
| OpenAI Realtime | Paid | Best | Several | Best quality, not free |
| ElevenLabs Agents / Hume EVI | Paid (small free tiers) | Good | Best-sounding and most emotive | Good for a polished demo voice |

**Recommendation:** Gemini Live as the default, behind a `VoiceProvider` interface, with Pipecat local as a fallback. Say "Cynox, private mode" to switch to the local stack for sensitive tasks.

---

## 4. Capabilities and the free way to build each

| Capability | Implementation | Free? | Risk |
|---|---|---|---|
| Open, quit or switch apps; volume, brightness, DND; Finder ops | `osascript` (AppleScript/JXA), `open -a`, `shortcuts run "<name>"` | ✅ | Low |
| Click and type inside any app | Accessibility API via `pyobjc` (AXUIElement); screenshot + Gemini vision when the AX tree isn't enough | ✅ | Medium, so add a confirm step |
| Screen understanding ("what's on my screen?") | `screencapture -x` → Gemini Flash vision | ✅ free tier | Privacy |
| Calendar | **Google Calendar API** (OAuth, free) *or* EventKit via pyobjc (Apple Calendar, which syncs Google/iCloud) | ✅ | Low |
| Email | **Gmail API**: draft by default, send only after voice confirmation | ✅ | Low |
| Telegram | **Telethon (MTProto) logged in as your user account**: free api_id/api_hash from my.telegram.org. Official and allowed | ✅ | Low |
| WhatsApp, sending | **`whatsapp://send?phone=…&text=…`** URL scheme opens the desktop app, then an AX/AppleScript key press sends it. Uses the real app, so ban risk is lowest | ✅ | Low |
| WhatsApp, reading/replying | whatsmeow-based MCP (e.g. Whasapo, Personal WhatsApp MCP) | ✅ | ⚠️ Unofficial client, against WhatsApp ToS, possible account ban. Use only if you accept that risk |
| Reminders and timers | EventKit Reminders or a local scheduler | ✅ | Low |
| Web search | Gemini's built-in Google Search grounding in Live | ✅ | Low |
| Memory ("remember that…") | SQLite + sqlite-vec + local embeddings (Ollama `nomic-embed-text`) | ✅ | Low |
| Daily briefing | Scheduler: calendar + unread mail + weather (Open-Meteo, free, no key) | ✅ | Low |

**macOS permissions CYNOX will need:** Microphone, Accessibility, Automation (per app), Screen Recording. Ship one signed helper app so permissions stick between restarts.

---

## 5. Build phases

1. **Core loop**: Gemini Live session, female voice, push-to-talk hotkey, 5 Mac tools (open app, volume, time and date, search, notes). *Done when:* "Cynox, open Spotify and set volume to 30%" works.
2. **Calendar + Gmail**: OAuth, "what's my day", "move my 3pm to Friday", draft-then-confirm email.
3. **Messaging**: Telegram (Telethon), WhatsApp send via URL scheme, contact resolver (macOS Contacts via pyobjc).
4. **Brains + memory**: deep-task hand-off, memory store, daily briefing, screen awareness.
5. **Polish**: wake word "Hey Cynox", orb overlay, private mode (Pipecat local), session resumption, audit log viewer.

## 6. Repo layout

```
friday/
  core/            # session, router, confirm gate, memory, scheduler
  voice/           # gemini_live.py, pipecat_local.py  (VoiceProvider)
  mcp_servers/     # mac_ctl/, calendar/, gmail/, telegram/, whatsapp/
  app/             # menu-bar + overlay
  tests/
  .env.example     # GEMINI_API_KEY, TG_API_ID, TG_API_HASH, GOOGLE_OAUTH_JSON
```
