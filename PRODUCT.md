# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Stack
Plain HTML/CSS/JS, no build step. Served locally by the Python core (FastAPI on 127.0.0.1:8765) and later wrapped in a native floating window (pywebview or Tauri).

## Users
The builder, using CYNOX as a daily personal assistant on a MacBook Air M4. It also gets shown to other people: demo videos, university, portfolio. So it has to make sense to someone seeing it for the first time, not only to its owner.

## Product Purpose
CYNOX is a voice-first, female-voiced personal assistant for macOS. It controls the Mac (apps, volume, notes, and later screen actions), manages calendar and email, and sends WhatsApp and Telegram messages, all on free APIs. It works when the user can talk to it naturally, see at a glance what it heard, what it's doing and what it did, and trust that it never sends or deletes anything without saying so first.

## Positioning
Most open-source "JARVIS" projects are voice plus a tool list with no messaging and no consent step. CYNOX treats messaging as a first-class feature and has a spoken confirmation gate on every outward action, so you can see every action before it happens.

## Operating Context
- Lives on the desktop while the user works in other apps.
- Two presences: a compact floating orb by default, expandable into a full window showing conversation, tool activity and status.
- Voice is the main input. Typing is a fallback. Push-to-talk hotkey now, wake word "Hey Cynox" later.
- Voice backend: Gemini Live native audio (default), with a local offline stack as a later "private mode".

## Capabilities and Constraints
- Phase 1: voice loop, transcripts, and Mac tools (open/quit app, volume, date/time, Apple Notes, web search).
- Later: Calendar, Gmail, Telegram, WhatsApp, memory, briefings, screen awareness.
- The UI has to show these states: idle, listening, thinking, speaking, running a tool, waiting for confirmation, offline/error.
- WebSocket protocol is defined in `core/protocol.py`. Mic and speaker audio are handled by `ui/audio.js`.

## Brand Commitments
- Name: CYNOX, pronounced "SAI-nox". Feminine assistant persona: a supportive friend who is funny, with kind humour that never comes at the user's expense.
- Look (chosen by the user, 21 Nov 2026): Cyno Brain's chest-screen language (living particle and neuron-brain scene, minimal glass, one large spoken line, glowing talk button), recoloured light pink ("Blush"), with a dark-pink "Night" option. The scene code is copied from cyno-brain into `ui/scene/`.
- The user explicitly asked that it NOT look AI-generated.
- Do not use Marvel/Iron Man branding, logos, or a recreation of the film's HUD. CYNOX is original.

## Evidence on Hand
No logo, screenshots or other assets yet.

## Product Principles
1. Never surprise the user: any action that leaves the Mac is shown and confirmed.
2. Glanceable state: at any moment you can tell whether CYNOX is listening, thinking or acting.
3. Out of the way until called; the orb shouldn't compete with the user's work.
4. Reads well to a first-time viewer, so it demos itself.
