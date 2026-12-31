"""The only code that talks to Telegram.

Two layers keep it read only:

1. This module only calls reading methods of Telethon (iter_dialogs, iter_messages,
   get_input_entity, get_me). There is no code that sends, edits, deletes, forwards or marks
   anything as read; tests/test_guard.py checks the source for such calls.
2. GuardedClient refuses, before it leaves the process, every MTProto request that is not in
   ALLOWED_REQUESTS. Even a bug, or a Telethon method that does more than its name says, cannot
   send a message or mark a chat as read: those requests are simply not on the list.

What this does not change: the session string can do everything your account can do. Anyone who
gets it can use it with another client. Keep it secret, and revoke it in Telegram (Settings >
Devices) if in doubt.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from datetime import datetime

from telethon import TelegramClient, errors, utils
from telethon.sessions import StringSession
from telethon.tl import functions, types

from . import __version__
from .config import Settings

log = logging.getLogger("telegram_mcp_readonly.telegram")

# Every MTProto request the server may send. All of them only read. Notably absent:
# messages.SendMessage, messages.ReadHistory, channels.ReadHistory, messages.ReadMentions,
# account.UpdateStatus (online status), any Edit/Delete/Forward/Join/Leave request.
ALLOWED_REQUESTS: frozenset[type] = frozenset({
    functions.help.GetConfigRequest,                # connection setup
    functions.PingRequest,                          # keep-alive
    functions.PingDelayDisconnectRequest,
    functions.updates.GetStateRequest,              # Telethon's update loop (reads only)
    functions.updates.GetDifferenceRequest,
    functions.updates.GetChannelDifferenceRequest,
    functions.users.GetUsersRequest,                # get_me, entity resolution
    functions.messages.GetChatsRequest,
    functions.channels.GetChannelsRequest,
    functions.contacts.ResolveUsernameRequest,      # @username in ALLOWED_CHATS
    functions.messages.GetDialogsRequest,           # list of chats
    functions.messages.GetPeerDialogsRequest,
    functions.messages.GetHistoryRequest,           # messages of a chat
    functions.messages.SearchRequest,               # search in a chat
    functions.messages.GetMessagesRequest,          # messages by ID
    functions.channels.GetMessagesRequest,
})


class ReadOnlyViolation(RuntimeError):
    """A request that is not on the read-only list was about to be sent."""


class TelegramUnavailable(RuntimeError):
    """Telegram cannot be reached or the session is no longer valid. The message is for the model."""


class GuardedClient(TelegramClient):
    """A TelegramClient that only sends the requests in ALLOWED_REQUESTS. Every request, including
    Telethon's internal ones, goes through _call (connection setup aside, which only sends
    InitConnection(GetConfig))."""

    async def _call(self, sender, request, ordered=False, flood_sleep_threshold=None):
        requests = request if utils.is_list_like(request) else [request]
        for r in requests:
            if type(r) not in ALLOWED_REQUESTS:
                log.error("Blocked %s: not a read-only request", type(r).__name__)
                raise ReadOnlyViolation(f"{type(r).__name__} is not allowed: this server is read only.")
        return await super()._call(sender, request, ordered=ordered, flood_sleep_threshold=flood_sleep_threshold)


@dataclass(frozen=True)
class Chat:
    id: int                 # "marked" ID: -100... for channels and supergroups, negative for small groups
    name: str
    kind: str               # user, bot, group, supergroup, channel
    username: str | None
    unread: int
    last_date: datetime | None


@dataclass(frozen=True)
class Message:
    chat_id: int
    id: int
    date: datetime
    sender_id: int | None
    sender: str
    from_me: bool
    text: str
    media: str | None       # "photo", "file: report.pdf", "poll: question"... never downloaded
    reply_to: int | None
    service: str | None     # "user joined", "pinned a message"...


def _kind(entity) -> str:
    if isinstance(entity, types.User):
        return "bot" if entity.bot else "user"
    if isinstance(entity, types.Channel):
        return "supergroup" if entity.megagroup else "channel"
    return "group"


def _media(msg) -> str | None:
    if msg.media is None or isinstance(msg.media, types.MessageMediaWebPage):
        return None
    if msg.photo:
        return "photo"
    if msg.voice:
        return "voice message"
    if msg.video_note:
        return "video message"
    if msg.video:
        return "video"
    if msg.sticker:
        return "sticker"
    if msg.gif:
        return "gif"
    if msg.poll:
        question = msg.poll.poll.question
        return f"poll: {getattr(question, 'text', question)}"
    if msg.geo:
        return "location"
    if msg.contact:
        return "contact"
    if msg.document:
        name = msg.file.name if msg.file else None
        return f"file: {name}" if name else "file"
    return type(msg.media).__name__.removeprefix("MessageMedia").lower() or "media"


def _service(msg) -> str | None:
    if not isinstance(msg, types.MessageService):
        return None
    return type(msg.action).__name__.removeprefix("MessageAction")


def to_message(chat_id: int, msg) -> Message:
    sender = msg.sender
    return Message(
        chat_id=chat_id,
        id=msg.id,
        date=msg.date,
        sender_id=msg.sender_id,
        sender=utils.get_display_name(sender) if sender else "",
        from_me=bool(msg.out),
        text=msg.message or "",
        media=_media(msg),
        reply_to=msg.reply_to.reply_to_msg_id if getattr(msg, "reply_to", None) else None,
        service=_service(msg),
    )


def new_client(settings: Settings, session: str = "", *, guarded: bool = True) -> TelegramClient:
    cls = GuardedClient if guarded else TelegramClient
    return cls(StringSession(session), settings.api_id, settings.api_hash,
               device_model="telegram-mcp-readonly", app_version=__version__,
               receive_updates=False, flood_sleep_threshold=30)


class TelethonBackend:
    """Reads chats and messages. Keeps nothing on disk: the session is a string held in memory."""

    DIALOGS_TTL = 300

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.client = new_client(settings, settings.session)
        self._lock = asyncio.Lock()
        self._dialogs: list[Chat] = []
        self._dialogs_at = 0.0

    async def _ready(self) -> None:
        async with self._lock:
            if not self.client.is_connected():
                try:
                    await self.client.connect()
                except (OSError, ConnectionError) as exc:
                    raise TelegramUnavailable(f"Cannot reach Telegram: {exc}") from exc
                if not await self.client.is_user_authorized():
                    await self.client.disconnect()
                    raise TelegramUnavailable("The Telegram session is no longer valid: the owner must run "
                                              "`telegram-mcp-readonly login` again.")

    async def dialogs(self) -> list[Chat]:
        """Every dialog of the account (cached a few minutes). It also fills Telethon's in-memory
        entity cache, which iter_messages needs."""
        await self._ready()
        if self._dialogs and time.monotonic() - self._dialogs_at < self.DIALOGS_TTL:
            return self._dialogs
        chats = []
        try:
            async for d in self.client.iter_dialogs():
                chats.append(Chat(id=d.id, name=d.name or "", kind=_kind(d.entity),
                                  username=(getattr(d.entity, "username", None) or None),
                                  unread=d.unread_count, last_date=d.date))
        except errors.FloodWaitError as exc:
            raise TelegramUnavailable(f"Telegram asks to wait {exc.seconds} s before reading more.") from exc
        except errors.RPCError as exc:
            raise TelegramUnavailable(f"Telegram refused the request: {exc}") from exc
        self._dialogs, self._dialogs_at = chats, time.monotonic()
        return chats

    async def resolve_username(self, username: str) -> int | None:
        await self._ready()
        try:
            return utils.get_peer_id(await self.client.get_input_entity(username))
        except (ValueError, errors.RPCError):
            return None

    async def messages(self, chat_id: int, *, limit: int, offset_id: int = 0, search: str | None = None,
                       reverse: bool = False) -> list[Message]:
        """Messages of one chat, newest first (oldest first with reverse=True, then offset_id is
        an exclusive lower bound instead of an upper one)."""
        await self._ready()
        try:
            return [to_message(chat_id, m) async for m in self.client.iter_messages(
                chat_id, limit=limit, offset_id=offset_id, search=search or None, reverse=reverse)]
        except errors.FloodWaitError as exc:
            raise TelegramUnavailable(f"Telegram asks to wait {exc.seconds} s before reading more.") from exc
        except errors.RPCError as exc:
            raise TelegramUnavailable(f"Telegram refused the request: {exc}") from exc

    async def whoami(self) -> str:
        await self._ready()
        me = await self.client.get_me()
        return f"{utils.get_display_name(me)} (id {me.id})"

    async def close(self) -> None:
        if self.client.is_connected():
            await self.client.disconnect()
