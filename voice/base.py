from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator

# events() yields either bytes (24 kHz PCM16 model audio) or dict (protocol events).
Out = bytes | dict


class VoiceProvider(ABC):
    name: str = "base"
    voice: str = ""

    @abstractmethod
    async def start(self) -> None: ...

    @abstractmethod
    async def send_audio(self, pcm16_16k: bytes) -> None: ...

    @abstractmethod
    async def send_text(self, text: str) -> None: ...

    @abstractmethod
    async def interrupt(self) -> None: ...

    @abstractmethod
    def events(self) -> AsyncIterator[Out]: ...

    @abstractmethod
    async def close(self) -> None: ...

    async def set_mic(self, on: bool) -> None:  # optional hook
        return None
