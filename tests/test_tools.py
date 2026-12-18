from types import SimpleNamespace
from typing import Any

import pytest
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError
from telethon.errors import FloodWaitError
from telethon.tl.types import PeerUser

from app import tools
from app.safety import SERVICE_HIDDEN, SERVICE_ID
from app.tg import format_message, hidden_text

LOGIN: str = "Login code: 52817. Do not give this code to anyone!"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(autouse=True)
def signed_in(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tools, "current_user", lambda: "ann")
    tools.write_pause.clear()


class FakeTelegram:
    def __init__(self, cached: bool = True, messages: list[Any] | None = None) -> None:
        self.cached: bool = cached
        self.messages: list[Any] = messages or []
        self.dialogs_loaded: int = 0

    async def get_messages(self, peer: Any, limit: int = 0, ids: Any = None) -> list[Any]:
        if ids is not None:
            return [next((m for m in self.messages if m.id == i), None) for i in ids]
        if not self.cached:
            raise ValueError("Could not find the input entity")
        return [SimpleNamespace(message=LOGIN)]

    async def get_dialogs(self, limit: Any = None) -> list[Any]:
        self.dialogs_loaded += 1
        self.cached = True
        return []


@pytest.mark.anyio
@pytest.mark.parametrize(("mode", "text"), [("text", "52817"), ("html", "5&#50;817"), ("text", "٥٢٨١٧"),
                                            ("text", "５２８１７"), ("markdown", "**5**2817")])
async def test_guard_refuses_codes(mode: tools.ParseMode, text: str) -> None:
    with pytest.raises(ToolError, match="login code"):
        await tools.guard_outgoing(FakeTelegram(), mode, text)


@pytest.mark.anyio
async def test_guard_checks_filename_and_pauses_writes() -> None:
    tg: Any = FakeTelegram()
    await tools.guard_outgoing(tg, "text", "hello", "photo.jpg")
    with pytest.raises(ToolError, match="login code"):
        await tools.guard_outgoing(tg, "text", None, "52817.txt")
    with pytest.raises(ToolError, match="paused"):
        await tools.guard_outgoing(tg, "text", "hello")


@pytest.mark.anyio
async def test_guard_loads_dialogs_when_service_chat_not_cached() -> None:
    tg: Any = FakeTelegram(cached=False)
    with pytest.raises(ToolError, match="login code"):
        await tools.guard_outgoing(tg, "text", "52817")
    assert tg.dialogs_loaded == 1


@pytest.mark.anyio
async def test_ids_from_another_chat_are_not_used() -> None:
    tg: Any = FakeTelegram(messages=[SimpleNamespace(id=1)])
    assert [m.id for m in await tools.own_messages(tg, "chat", [1, 2])] == [1]
    with pytest.raises(ToolError, match="none of these"):
        await tools.own_messages(tg, "chat", [5])


def test_forwarded_service_message_hidden() -> None:
    msg: Any = SimpleNamespace(id=3, date=None, chat_id=42, sender_id=42, sender=None, out=True, reply_to=None,
                               media=None, message=LOGIN,
                               fwd_from=SimpleNamespace(from_id=PeerUser(SERVICE_ID), saved_from_peer=None))
    assert hidden_text(msg) == SERVICE_HIDDEN
    assert "52817" not in str(format_message(msg, None))


@pytest.mark.anyio
async def test_flood_wait_reported_not_retried() -> None:
    calls: list[int] = []
    mcp: FastMCP[Any] = FastMCP("t", middleware=[tools.TelegramErrors()])

    @mcp.tool
    async def flood() -> str:
        calls.append(1)
        raise FloodWaitError(request=None, capture=37)

    async with Client(mcp) as client:
        with pytest.raises(ToolError, match="wait 37 s"):
            await client.call_tool("flood", {})
    assert calls == [1]
