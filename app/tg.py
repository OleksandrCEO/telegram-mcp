"""Telethon access: one client per user (own session file), sign-in, entity parsing and output formatting."""

import asyncio
import os
from datetime import datetime
from getpass import getpass
from pathlib import Path
from typing import Any

import qrcode
from telethon import TelegramClient, utils
from telethon.errors import SessionPasswordNeededError
from telethon.sessions import SQLiteSession
from telethon.tl.functions.messages import GetDialogFiltersRequest
from telethon.tl.types import Channel, Chat, User

from app.config import settings
from app.safety import SECRET_HIDDEN, SERVICE_HIDDEN, SERVICE_ID, flags, is_secret, untrusted

MAX_PAGE: int = 100


class NotLinked(Exception):
    """The user has no authorized Telegram session yet."""


def session_file(user: str) -> str:
    """Session path for Telethon (without `.session`); dirs 0700 and the file 0600 before Telethon writes to it."""
    path: Path = settings.session_path(user)
    for folder in (settings.data_dir, path.parent):
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(folder, 0o700)
    file: Path = path.with_suffix(".session")
    file.touch(mode=0o600, exist_ok=True)
    os.chmod(file, 0o600)
    return str(path)


def linked(user: str) -> bool:
    """The user's session file holds an auth key (it may still have been revoked from the phone)."""
    file: Path = settings.session_path(user).with_suffix(".session")
    if not file.exists():
        return False
    session: SQLiteSession = SQLiteSession(str(settings.session_path(user)))
    try:
        return session.auth_key is not None
    finally:
        session.close()


def new_client(user: str) -> TelegramClient:
    if not settings.telegram_api_id or not settings.telegram_api_hash:
        raise SystemExit("TELEGRAM_API_ID / TELEGRAM_API_HASH are not set")
    # flood_sleep_threshold=0: every FloodWaitError reaches the caller, Telethon never sleeps and retries by itself.
    return TelegramClient(session_file(user), settings.telegram_api_id, settings.telegram_api_hash,
                          flood_sleep_threshold=0)


async def sign_in(client: TelegramClient) -> None:
    """QR login (the phone code often never arrives), with the 2FA password fallback. Interactive, admin-only."""
    qr: Any = await client.qr_login()
    while True:
        code: qrcode.QRCode = qrcode.QRCode(border=1)
        code.add_data(qr.url)
        code.print_ascii(invert=True)
        print("Phone: Telegram → Settings → Devices → Link Desktop Device → scan (the code refreshes on expiry)")
        try:
            await qr.wait()
            return
        except TimeoutError:
            await qr.recreate()
        except SessionPasswordNeededError:
            await client.sign_in(password=getpass("2FA password: "))
            return


class Pool:
    """Connected clients by username, opened on first use."""

    def __init__(self) -> None:
        self.clients: dict[str, TelegramClient] = {}
        self.locks: dict[str, asyncio.Lock] = {}

    async def get(self, user: str) -> TelegramClient:
        async with self.locks.setdefault(user, asyncio.Lock()):
            client: TelegramClient | None = self.clients.get(user)
            if client is not None and client.is_connected():
                return client
            client = new_client(user)
            await client.connect()
            if not await client.is_user_authorized():
                await client.disconnect()
                raise NotLinked(f"Telegram is not linked for {user!r}: the admin runs `login {user}` first")
            self.clients[user] = client
            return client

    async def drop(self, user: str) -> None:
        """Forget the user's client: the next call reopens the session file (e.g. after a new `login`)."""
        async with self.locks.setdefault(user, asyncio.Lock()):
            client: TelegramClient | None = self.clients.pop(user, None)
        if client is not None:
            await client.disconnect()

    async def close(self) -> None:
        for user in list(self.clients):
            await self.drop(user)


# --- arguments ---

def parse_chat(ref: str | int) -> str | int:
    """Chat id from list_chats (int or numeric string), @username, t.me link or invite link."""
    if isinstance(ref, int):
        return ref
    ref = ref.strip()
    if ref.lstrip("-").isdigit():
        return int(ref)
    if not ref:
        raise ValueError("chat is empty")
    return ref


def page_args(limit: int, before_id: int | None, before_date: datetime | None) -> dict[str, Any]:
    """Telethon iter_messages kwargs: newest first, strictly older than before_id / before_date."""
    if not 1 <= limit <= MAX_PAGE:
        raise ValueError(f"limit must be 1..{MAX_PAGE}")
    if before_id is not None and before_id < 1:
        raise ValueError("before_id must be a positive message id")
    args: dict[str, Any] = {"limit": limit}
    if before_id:
        args["offset_id"] = before_id
    if before_date:
        args["offset_date"] = before_date
    return args


# --- output ---

def chat_type(entity: Any) -> str:
    if isinstance(entity, User):
        return "bot" if entity.bot else "user"
    if isinstance(entity, Channel):
        return "channel" if entity.broadcast else "group"
    if isinstance(entity, Chat):
        return "group"
    return type(entity).__name__.lower()


def display_name(entity: Any) -> str:
    return utils.get_display_name(entity) if entity is not None else ""


def is_service(peer_id: int | None) -> bool:
    return peer_id == SERVICE_ID


def message_link(entity: Any, msg_id: int) -> str | None:
    username: str | None = getattr(entity, "username", None)
    if username:
        return f"https://t.me/{username}/{msg_id}"
    if isinstance(entity, Channel):
        return f"https://t.me/c/{entity.id}/{msg_id}"
    return None


def media_type(msg: Any) -> str | None:
    if not msg.media:
        return None
    for kind in ("photo", "sticker", "gif", "video_note", "video", "voice", "audio", "poll", "contact", "geo"):
        if getattr(msg, kind, None):
            return kind
    return "document" if msg.document else type(msg.media).__name__.removeprefix("MessageMedia").lower()


def forwarded_from(msg: Any) -> list[int | None]:
    fwd: Any = getattr(msg, "fwd_from", None)
    if fwd is None:
        return []
    return [utils.get_peer_id(peer) if peer else None for peer in (fwd.from_id, fwd.saved_from_peer)]


def hidden_text(msg: Any) -> str | None:
    """Placeholder for a message whose text never leaves the server, None if it can be shown."""
    if any(is_service(peer) for peer in (msg.chat_id, msg.sender_id, *forwarded_from(msg))):
        return SERVICE_HIDDEN
    if settings.hide_secret_messages and is_secret(msg.message):
        return SECRET_HIDDEN
    return None


def format_message(msg: Any, chat: Any) -> dict[str, Any]:
    hidden: str | None = hidden_text(msg)
    reply_to: Any = msg.reply_to
    return {
        "id": msg.id,
        "date": msg.date.isoformat() if msg.date else None,
        "chat_id": msg.chat_id,
        "sender_id": msg.sender_id,
        "sender": untrusted(display_name(msg.sender)),
        "out": msg.out,
        "reply_to": getattr(reply_to, "reply_to_msg_id", None),
        "media": media_type(msg),
        "text": hidden or untrusted(msg.message),
        "flags": [] if hidden else flags(msg.message),
        "link": message_link(chat, msg.id),
    }


def format_dialog(dialog: Any) -> dict[str, Any]:
    return {
        "id": dialog.id,
        "name": untrusted(dialog.name),
        "type": chat_type(dialog.entity),
        "username": getattr(dialog.entity, "username", None),
        "unread": dialog.unread_count,
        "last_message_date": dialog.date.isoformat() if dialog.date else None,
        "pinned": dialog.pinned,
        "archived": dialog.archived,
    }


async def folder_peer_ids(client: TelegramClient, title: str) -> set[int]:
    """Peer ids listed explicitly in a folder (dialog filter) with this title."""
    result: Any = await client(GetDialogFiltersRequest())
    names: list[str] = []
    for folder in getattr(result, "filters", result):
        name: Any = getattr(folder, "title", None)
        name = getattr(name, "text", name)
        if name is None:
            continue
        names.append(name)
        if name.casefold() == title.casefold():
            # ponytail: rule-based members (all contacts, all groups...) are not expanded, only listed peers.
            return {utils.get_peer_id(peer) for peer in [*folder.include_peers, *folder.pinned_peers]}
    raise ValueError(f"folder {title!r} not found; folders: {', '.join(names) or 'none'}")
