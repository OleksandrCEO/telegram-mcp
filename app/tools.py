"""MCP tools. Each call acts on the Telegram account of the signed-in user (the OAuth token's subject)."""

import base64
import binascii
import io
import time
from datetime import datetime
from typing import Annotated, Any, Literal

from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_access_token
from fastmcp.server.middleware import Middleware, MiddlewareContext
from fastmcp.utilities.types import File, Image
from pydantic import Field
from telethon import TelegramClient, utils
from telethon.errors import FloodError, RPCError, UnauthorizedError
from telethon.extensions import html, markdown
from telethon.tl.functions.channels import GetFullChannelRequest, JoinChannelRequest
from telethon.tl.functions.messages import GetFullChatRequest, ImportChatInviteRequest, SendReactionRequest
from telethon.tl.functions.users import GetFullUserRequest
from telethon.tl.types import Channel, Chat, ReactionEmoji, User

from app.safety import SERVICE_ID, UNTRUSTED_NOTICE, contains_code, service_codes, untrusted
from app.tg import (
    MAX_PAGE,
    NotLinked,
    Pool,
    chat_type,
    display_name,
    folder_peer_ids,
    format_dialog,
    format_message,
    hidden_text,
    is_service,
    message_link,
    page_args,
    parse_chat,
)

MAX_FILE: int = 20 * 1024 * 1024
WRITE_PAUSE: int = 600
SEARCH_SCAN: int = 5  # search reads up to limit × this to fill a page around hidden hits
TEXT_MIME: tuple[str, ...] = ("text/", "application/json", "application/xml", "application/javascript")
DIALOG_SCAN: int = 1000

pool: Pool = Pool()
write_pause: dict[str, float] = {}

ChatRef = Annotated[str, Field(description="Chat id from telegram_list_chats, @username or t.me link")]
Limit = Annotated[int, Field(ge=1, le=MAX_PAGE)]
MessageIds = Annotated[list[int], Field(min_length=1, max_length=MAX_PAGE)]
ParseMode = Literal["text", "markdown", "html"]


class TelegramErrors(Middleware):
    """Turn Telegram failures into clear tool errors; a flood wait is reported, never slept through or retried."""

    async def on_call_tool(self, context: MiddlewareContext[Any], call_next: Any) -> Any:
        try:
            return await call_next(context)
        except Exception as e:
            # FastMCP wraps a tool's exception in a ToolError: the Telegram error is its cause.
            cause: BaseException = e.__cause__ if isinstance(e, ToolError) and e.__cause__ else e
            if isinstance(cause, FloodError):
                wait: Any = getattr(cause, "seconds", "?")
                raise ToolError(f"Telegram rate limit: wait {wait} s before this action. Not retried.") from cause
            if isinstance(cause, UnauthorizedError):
                user: str = current_user()
                await pool.drop(user)
                raise ToolError(f"The Telegram session of {user!r} is no longer valid (logged out or revoked): "
                                f"the admin runs `login {user}` again") from cause
            if isinstance(cause, RPCError):
                raise ToolError(f"Telegram error: {cause.message}") from cause
            if isinstance(cause, (NotLinked, ValueError)):
                raise ToolError(str(cause)) from cause
            raise


def current_user() -> str:
    token: Any = get_access_token()
    if token is None or not token.subject:
        raise ToolError("not authenticated")
    return str(token.subject)


async def client() -> TelegramClient:
    return await pool.get(current_user())


async def entity(tg: TelegramClient, chat: str) -> Any:
    return await tg.get_entity(parse_chat(chat))


async def recent_codes(tg: TelegramClient) -> set[str]:
    """Login codes in the latest service-account messages."""
    try:
        recent: list[Any] = await tg.get_messages(SERVICE_ID, limit=20)
    except ValueError:  # the service account is not in the entity cache (e.g. after import-session)
        if getattr(tg, "_mcp_dialogs_loaded", False):
            return set()  # all dialogs were loaded once and it was not there: no service dialog, no codes
        await tg.get_dialogs(limit=None)
        tg._mcp_dialogs_loaded = True
        return await recent_codes(tg)
    return service_codes([m.message or "" for m in recent])


async def guard_outgoing(tg: TelegramClient, mode: ParseMode, *texts: str | None) -> None:
    """Refuse text that carries a login code; after a refusal the user's write tools pause (no guessing oracle)."""
    user: str = current_user()
    paused: float = write_pause.get(user, 0) - time.time()
    if paused > 0:
        raise ToolError(f"Write tools are paused for {int(paused)} s after a refused login code.")
    codes: set[str] = await recent_codes(tg)
    parse: Any = {"html": html.parse, "markdown": markdown.parse}.get(mode)
    checked: list[str] = [t for t in texts if t] + [parse(t)[0] for t in texts if t and parse]
    if any(contains_code(text, codes) for text in checked):
        write_pause[user] = time.time() + WRITE_PAUSE
        raise ToolError("Refused: the text contains a Telegram login code. Login codes are never sent.")


async def own_messages(tg: TelegramClient, peer: Any, ids: list[int]) -> list[Any]:
    """Messages with these ids in this chat (ids of private chats are account-wide: never trust them blindly)."""
    found: list[Any] = [m for m in await tg.get_messages(peer, ids=ids) if m is not None]
    if not found:
        raise ToolError("none of these message ids exist in this chat")
    return found


def parse_mode(mode: ParseMode) -> str | None:
    return None if mode == "text" else mode


# --- read ---

async def telegram_status() -> dict[str, Any]:
    """The signed-in user and their Telegram account."""
    user: str = current_user()
    try:
        tg: TelegramClient = await pool.get(user)
    except NotLinked as e:
        return {"user": user, "linked": False, "detail": str(e)}
    me: Any = await tg.get_me()
    return {"user": user, "linked": True, "connected": tg.is_connected(),
            "telegram": {"id": me.id, "name": display_name(me), "username": me.username, "premium": bool(me.premium)}}


async def telegram_list_chats(
        type: Literal["user", "group", "channel", "bot"] | None = None,
        folder: Annotated[str | None, Field(description="Folder (dialog filter) title")] = None,
        name: Annotated[str | None, Field(description="Case-insensitive part of the chat name")] = None,
        unread_only: bool = False,
        archived: Annotated[bool | None, Field(description="True: only archived, False: only main list")] = None,
        limit: Limit = 50) -> dict[str, Any]:
    """Dialogs, most recent first, with type, unread count and last message date."""
    tg: TelegramClient = await client()
    peers: set[int] | None = await folder_peer_ids(tg, folder) if folder else None
    chats: list[dict[str, Any]] = []
    # ponytail: filters scan at most DIALOG_SCAN dialogs; page by offset_date if accounts outgrow it.
    async for dialog in tg.iter_dialogs(limit=DIALOG_SCAN, archived=archived):
        if ((type and chat_type(dialog.entity) != type) or (peers is not None and dialog.id not in peers)
                or (name and name.casefold() not in dialog.name.casefold())
                or (unread_only and not dialog.unread_count)):
            continue
        chats.append(format_dialog(dialog))
        if len(chats) >= limit:
            break
    return {"notice": UNTRUSTED_NOTICE, "chats": chats}


async def telegram_read_chat(
        chat: ChatRef, limit: Limit = 30,
        before_id: Annotated[int | None, Field(description="Only messages older than this id")] = None,
        before_date: Annotated[datetime | None, Field(description="Only messages before this time")] = None,
) -> dict[str, Any]:
    """Messages of one chat, newest first. Pass next_before_id back as before_id for the next page."""
    tg: TelegramClient = await client()
    peer: Any = await entity(tg, chat)
    messages: list[dict[str, Any]] = [format_message(m, peer) async for m in
                                      tg.iter_messages(peer, **page_args(limit, before_id, before_date))]
    return {"notice": UNTRUSTED_NOTICE,
            "chat": {"id": utils.get_peer_id(peer), "name": untrusted(display_name(peer)), "type": chat_type(peer)},
            "messages": messages, "next_before_id": messages[-1]["id"] if len(messages) == limit else None}


async def telegram_search_messages(query: Annotated[str, Field(min_length=1)],
                                   chat: Annotated[str | None, Field(description="Omit to search all chats")] = None,
                                   limit: Limit = 30, before_id: int | None = None) -> dict[str, Any]:
    """Full-text search in one chat or across all chats, newest first."""
    tg: TelegramClient = await client()
    peer: Any = await entity(tg, chat) if chat else None
    if peer is not None and is_service(utils.get_peer_id(peer)):
        raise ToolError("Refused: the Telegram service chat holds login codes and is not searchable.")
    page_args(limit, before_id, None)  # validates the arguments
    messages: list[dict[str, Any]] = []
    # Hidden hits are skipped, not shown: a hit would confirm a guessed code or password.
    async for m in tg.iter_messages(peer, search=query, limit=limit * SEARCH_SCAN, offset_id=before_id or 0):
        if not hidden_text(m):
            messages.append(format_message(m, peer or m.chat))
            if len(messages) == limit:
                break
    return {"notice": UNTRUSTED_NOTICE, "messages": messages,
            "next_before_id": messages[-1]["id"] if len(messages) == limit and peer is not None else None}


async def telegram_get_chat(chat: ChatRef) -> dict[str, Any]:
    """Profile of a user, group or channel: name, username, bio/description, member count."""
    tg: TelegramClient = await client()
    peer: Any = await entity(tg, chat)
    about: str | None = None
    members: int | None = None
    if isinstance(peer, User):
        about = (await tg(GetFullUserRequest(peer))).full_user.about
    elif isinstance(peer, Channel):
        full: Any = (await tg(GetFullChannelRequest(peer))).full_chat
        about, members = full.about, full.participants_count
    elif isinstance(peer, Chat):
        full = (await tg(GetFullChatRequest(peer.id))).full_chat
        about, members = full.about, getattr(peer, "participants_count", None)
    return {"notice": UNTRUSTED_NOTICE, "id": utils.get_peer_id(peer), "type": chat_type(peer),
            "name": untrusted(display_name(peer)), "username": getattr(peer, "username", None),
            "about": untrusted(about), "members": members}


async def telegram_download_media(chat: ChatRef, message_id: int) -> Image | File | dict[str, Any]:
    """Media of one message, up to 20 MB: photo as image, text files as untrusted text, anything else as a file."""
    tg: TelegramClient = await client()
    peer: Any = await entity(tg, chat)
    if is_service(utils.get_peer_id(peer)):
        raise ToolError("Refused: the Telegram service chat holds login codes.")
    msg: Any = await tg.get_messages(peer, ids=message_id)
    if msg is None or not msg.media or msg.file is None:
        raise ToolError("message has no downloadable media")
    if hidden_text(msg):
        raise ToolError("Refused: this message is hidden (service message or potentially secret data).")
    if (msg.file.size or 0) > MAX_FILE:
        raise ToolError(f"media is {msg.file.size} bytes, the limit is {MAX_FILE}")
    data: bytes = await tg.download_media(msg, file=bytes)
    ext: str = (msg.file.ext or "").lstrip(".")
    if msg.photo:
        return Image(data=data, format=ext or "jpeg")
    if (msg.file.mime_type or "").startswith(TEXT_MIME):
        return {"notice": UNTRUSTED_NOTICE, "name": untrusted(msg.file.name),
                "text": untrusted(data.decode(errors="replace"))}
    # The sender's file name is third-party text: the returned file gets a neutral one.
    return File(data=data, format=ext or None, name=f"{message_id}.{ext or 'bin'}")


# --- write ---

async def telegram_send_message(chat: ChatRef, text: Annotated[str, Field(min_length=1, max_length=4096)],
                                reply_to: int | None = None, format: ParseMode = "text") -> dict[str, Any]:
    """Send a text message, optionally as a reply."""
    tg: TelegramClient = await client()
    await guard_outgoing(tg, format, text)
    peer: Any = await entity(tg, chat)
    msg: Any = await tg.send_message(peer, text, reply_to=reply_to, parse_mode=parse_mode(format))
    return {"id": msg.id, "link": message_link(peer, msg.id)}


async def telegram_send_file(chat: ChatRef, filename: Annotated[str, Field(min_length=1, max_length=255)],
                             content_base64: str, caption: Annotated[str | None, Field(max_length=1024)] = None,
                             reply_to: int | None = None, format: ParseMode = "text") -> dict[str, Any]:
    """Send a file (base64 content, up to 20 MB); images and videos are sent as media by their extension."""
    try:
        data: bytes = base64.b64decode(content_base64, validate=True)
    except binascii.Error as e:
        raise ToolError("content_base64 is not valid base64") from e
    if len(data) > MAX_FILE:
        raise ToolError(f"file is {len(data)} bytes, the limit is {MAX_FILE}")
    tg: TelegramClient = await client()
    await guard_outgoing(tg, format, caption, filename, _as_text(data))
    peer: Any = await entity(tg, chat)
    upload: io.BytesIO = io.BytesIO(data)
    upload.name = filename
    msg: Any = await tg.send_file(peer, upload, caption=caption, reply_to=reply_to, parse_mode=parse_mode(format))
    return {"id": msg.id, "link": message_link(peer, msg.id)}


async def telegram_edit_message(chat: ChatRef, message_id: int,
                                text: Annotated[str, Field(min_length=1, max_length=4096)],
                                format: ParseMode = "text") -> dict[str, Any]:
    """Edit the text (or caption) of an own message."""
    tg: TelegramClient = await client()
    await guard_outgoing(tg, format, text)
    peer: Any = await entity(tg, chat)
    msg: Any = await tg.edit_message(peer, message_id, text, parse_mode=parse_mode(format))
    return {"id": msg.id, "link": message_link(peer, msg.id)}


async def telegram_delete_messages(chat: ChatRef, message_ids: MessageIds,
                                   for_everyone: Annotated[bool, Field(description="False: only for me")] = True,
                                   ) -> dict[str, Any]:
    """Delete messages; for everyone where Telegram allows it."""
    tg: TelegramClient = await client()
    peer: Any = await entity(tg, chat)
    found: list[Any] = await own_messages(tg, peer, message_ids)
    results: list[Any] = await tg.delete_messages(peer, [m.id for m in found], revoke=for_everyone)
    return {"deleted": sum(r.pts_count for r in results)}


async def telegram_forward_messages(from_chat: ChatRef, message_ids: MessageIds, to_chat: ChatRef) -> dict[str, Any]:
    """Forward messages from one chat to another."""
    tg: TelegramClient = await client()
    source: Any = await entity(tg, from_chat)
    if is_service(utils.get_peer_id(source)):
        raise ToolError("Refused: messages of the Telegram service chat are never forwarded.")
    found: list[Any] = await own_messages(tg, source, message_ids)
    if any(hidden_text(m) for m in found):
        raise ToolError("Refused: hidden messages (service or potentially secret data) are never forwarded.")
    target: Any = await entity(tg, to_chat)
    sent: list[Any] = await tg.forward_messages(target, found)
    return {"ids": [m.id for m in sent if m is not None]}


async def telegram_react(chat: ChatRef, message_id: int,
                         emoji: Annotated[str | None, Field(description="e.g. 👍; omit to remove the reaction")] = None,
                         ) -> dict[str, Any]:
    """Set or remove a reaction on a message."""
    tg: TelegramClient = await client()
    peer: Any = await entity(tg, chat)
    reaction: list[Any] = [ReactionEmoji(emoticon=emoji)] if emoji else []
    await tg(SendReactionRequest(peer=peer, msg_id=message_id, reaction=reaction))
    return {"ok": True}


async def telegram_join_chat(target: Annotated[str, Field(description="@username, t.me link or invite link")],
                             ) -> dict[str, Any]:
    """Join a public group/channel or accept an invite link."""
    tg: TelegramClient = await client()
    invite_hash: str | None = _invite_hash(target)
    if invite_hash:
        result: Any = await tg(ImportChatInviteRequest(invite_hash))
    else:
        result = await tg(JoinChannelRequest(await entity(tg, target)))
    joined: Any = result.chats[0] if result.chats else None
    return {"id": utils.get_peer_id(joined) if joined else None, "name": untrusted(display_name(joined))}


def _as_text(data: bytes) -> str | None:
    """File content if it is UTF-8 text (checked for codes); binary files are not."""
    try:
        return data.decode()
    except UnicodeDecodeError:
        return None


def _invite_hash(target: str) -> str | None:
    username, is_invite = utils.parse_username(target)
    return username if is_invite else None


async def telegram_leave_chat(chat: ChatRef) -> dict[str, Any]:
    """Leave a group or channel."""
    tg: TelegramClient = await client()
    peer: Any = await entity(tg, chat)
    if isinstance(peer, User):
        raise ToolError("not a group or channel")
    await tg.delete_dialog(peer)
    return {"ok": True}


async def telegram_mark_read(chat: ChatRef,
                             max_id: Annotated[int | None, Field(description="Up to this id; omit for all")] = None,
                             ) -> dict[str, Any]:
    """Mark messages (and mentions) of a chat as read."""
    tg: TelegramClient = await client()
    await tg.send_read_acknowledge(await entity(tg, chat), max_id=max_id, clear_mentions=True)
    return {"ok": True}


READ: list[Any] = [telegram_status, telegram_list_chats, telegram_read_chat, telegram_search_messages,
                   telegram_get_chat, telegram_download_media]
WRITE: list[Any] = [telegram_send_message, telegram_send_file, telegram_edit_message, telegram_delete_messages,
                    telegram_forward_messages, telegram_react, telegram_join_chat, telegram_leave_chat,
                    telegram_mark_read]
