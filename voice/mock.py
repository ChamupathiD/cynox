"""MockProvider: exercises every UI state with no API key."""
from __future__ import annotations

import asyncio
import math
import os
import struct
import time
from collections.abc import AsyncIterator

from core import protocol
from core.tools import load_tools, registry
from voice.base import Out, VoiceProvider

BYTES_PER_SEC_IN = protocol.INPUT_SAMPLE_RATE * 2
MIN_AUDIO_BYTES = int(1.5 * BYTES_PER_SEC_IN)
PAUSE_SECS = 1.0
TONE_SECS = 2.0
CHUNK_MS = 40


def tone_chunks(secs: float = TONE_SECS, chunk_ms: int = CHUNK_MS, freq: float = 220.0):
    """Soft 24 kHz sine with a gentle amplitude envelope, as PCM16 LE chunks."""
    rate = protocol.OUTPUT_SAMPLE_RATE
    total = int(secs * rate)
    per = int(rate * chunk_ms / 1000)
    for start in range(0, total, per):
        n = min(per, total - start)
        samples = []
        for i in range(start, start + n):
            t = i / rate
            env = math.sin(math.pi * i / total) ** 2 * (0.55 + 0.45 * math.sin(2 * math.pi * 3.0 * t))
            samples.append(int(9000 * env * math.sin(2 * math.pi * freq * t)))
        yield struct.pack(f"<{n}h", *samples)


class MockProvider(VoiceProvider):
    name = "mock"

    def __init__(self, voice: str = "Kore") -> None:
        self.voice = voice
        self._q: asyncio.Queue[Out | None] = asyncio.Queue()
        self._bytes = 0
        self._last_audio = 0.0
        self._mic_on = True
        self._turn: asyncio.Task | None = None
        self._watcher: asyncio.Task | None = None
        self._closed = False
        self._listening = False
        self.chunk_delay = float(os.environ.get("FRIDAY_MOCK_CHUNK_DELAY", CHUNK_MS / 1000))
        self.pause_secs = float(os.environ.get("FRIDAY_MOCK_PAUSE", PAUSE_SECS))

    def _emit(self, ev: Out) -> None:
        self._q.put_nowait(ev)

    async def start(self) -> None:
        load_tools()
        self._watcher = asyncio.create_task(self._watch())

    async def send_audio(self, pcm16_16k: bytes) -> None:
        if self._turn and not self._turn.done():
            return
        self._bytes += len(pcm16_16k)
        self._last_audio = time.monotonic()
        if not self._listening:
            self._listening = True
            self._emit(protocol.state("listening"))

    async def set_mic(self, on: bool) -> None:
        self._mic_on = on
        if not on and self._bytes >= MIN_AUDIO_BYTES:
            self._start_turn("(mock) What time is it?")
        elif not on:
            self._reset_input()

    async def send_text(self, text: str) -> None:
        if self._turn and not self._turn.done():
            self._turn.cancel()
        self._start_turn(text)

    async def interrupt(self) -> None:
        if self._turn and not self._turn.done():
            self._turn.cancel()
            self._emit(protocol.interrupted())
            self._emit(protocol.state("idle"))
        self._reset_input()

    def _reset_input(self) -> None:
        self._bytes = 0
        if self._listening:
            self._listening = False
            self._emit(protocol.state("idle"))

    async def _watch(self) -> None:
        while not self._closed:
            await asyncio.sleep(0.1)
            if (
                self._bytes >= MIN_AUDIO_BYTES
                and not (self._turn and not self._turn.done())
                and time.monotonic() - self._last_audio >= self.pause_secs
            ):
                self._start_turn("(mock) What time is it?")

    def _start_turn(self, user_text: str) -> None:
        self._bytes = 0
        self._listening = False
        self._turn = asyncio.create_task(self._run_turn(user_text))

    async def _run_turn(self, user_text: str) -> None:
        try:
            words = user_text.split()
            for i in range(1, len(words) + 1):
                self._emit(protocol.transcript("user", " ".join(words[:i]), False))
            self._emit(protocol.transcript("user", user_text, True))
            self._emit(protocol.state("thinking"))
            await asyncio.sleep(0.2)

            call_id = "mock-1"
            self._emit(protocol.tool(call_id, "get_datetime", {}, "running"))
            ok, result = await registry.dispatch_ex("get_datetime", {})
            self._emit(protocol.tool(call_id, "get_datetime", {}, "done" if ok else "error", str(result)))

            reply = f"{result} This is the mock voice, so no real model is listening."
            rwords = reply.split()
            self._emit(protocol.state("speaking"))
            chunks = list(tone_chunks())
            step = max(1, len(chunks) // len(rwords))
            wi = 0
            for ci, chunk in enumerate(chunks):
                self._emit(chunk)
                if ci % step == 0 and wi < len(rwords):
                    wi += 1
                    self._emit(protocol.transcript("friday", " ".join(rwords[:wi]), False))
                await asyncio.sleep(self.chunk_delay)
            self._emit(protocol.transcript("friday", reply, True))
            self._emit(protocol.state("idle"))
        except asyncio.CancelledError:
            raise

    async def events(self) -> AsyncIterator[Out]:
        while True:
            ev = await self._q.get()
            if ev is None:
                return
            yield ev

    async def close(self) -> None:
        self._closed = True
        for t in (self._turn, self._watcher):
            if t and not t.done():
                t.cancel()
        self._q.put_nowait(None)
