"""What the tools can see: only the chats in ALLOWED_CHATS, formatted for the model.

Every tool goes through Reader.chat(), which refuses any chat that is not allowed, with the
same message whether the chat exists or not.
"""

from __future__ import annotations

import asyncio
import heapq
import logging
from typing import Any, Protocol

from .config import Settings
from .telegram import Chat, Message

log = logging.getLogger("telegram_mcp_readonly.reader")

MAX_LIMIT = 100


class ReaderError(Exception):
    """A user-facing error: the message reaches the model."""


class Backend(Protocol):
    async def dialogs(self) -> list[Chat]: ...
    async def resolve_username(self, username: str) -> int | None: ...
    async def messages(self, chat_id: int, *, limit: int, offset_id: int = 0, search: str | None = None,
                       reverse: bool = False) -> list[Message]: ...


class Reader:
    def __init__(self, settings: Settings, backend: Backend) -> None:
        self.settings = settings
        self.backend = backend
        self._usernames: dict[str, int | None] = {}  # resolved @usernames from ALLOWED_CHATS
        self._lock = asyncio.Lock()

    # ---- allowed chats ---------------------------------------------------

    async def allowed(self) -> tuple[list[Chat], list[str]]:
        """The allowed chats found in the account's dialogs, and the ALLOWED_CHATS entries that
        match none (left the chat, typo...)."""
        if not self.settings.allowed_chats:
            return [], []
        dialogs = await self.backend.dialogs()
        by_id = {c.id: c for c in dialogs}
        by_username = {c.username.lower(): c for c in dialogs if c.username}
        found: dict[int, Chat] = {}
        missing: list[str] = []
        for entry in self.settings.allowed_chats:
            chat = None
            if isinstance(entry, int):
                chat = by_id.get(entry)
            else:
                chat = by_username.get(entry)
                if chat is None:
                    async with self._lock:
                        if entry not in self._usernames:
                            self._usernames[entry] = await self.backend.resolve_username(entry)
                    chat = by_id.get(self._usernames[entry]) if self._usernames[entry] is not None else None
            if chat is None:
                missing.append(f"@{entry}" if isinstance(entry, str) else str(entry))
            else:
                found[chat.id] = chat
        return list(found.values()), missing

    async def chat(self, ref: int | str) -> Chat:
        """Find an allowed chat by ID, @username or exact name."""
        chats, _ = await self.allowed()
        text = str(ref).strip()
        matches: list[Chat] = []
        if not text:
            raise ReaderError("No chat given: use an id from list_chats.")
        if text.lstrip("-").isdigit():
            matches = [c for c in chats if c.id == int(text)]
        elif text.startswith("@"):
            matches = [c for c in chats if c.username and c.username.lower() == text[1:].lower()]
        else:
            matches = [c for c in chats if c.name.casefold() == text.casefold()]
        if len(matches) > 1:
            raise ReaderError(f"Several allowed chats are named '{text}': use the id from list_chats.")
        if not matches:
            raise ReaderError(f"'{text}' is not one of the chats this server may read: use an id from list_chats.")
        return matches[0]

    # ---- formatting --------------------------------------------------------

    def _chat(self, c: Chat) -> dict[str, Any]:
        out: dict[str, Any] = {"id": c.id, "name": c.name, "type": c.kind}
        if c.username:
            out["username"] = f"@{c.username}"
        if c.unread:
            out["unread"] = c.unread
        if c.last_date:
            out["last_message"] = c.last_date.astimezone(self.settings.tz).isoformat(timespec="minutes")
        return out

    def _link(self, chat: Chat, msg_id: int) -> str | None:
        if chat.kind not in {"channel", "supergroup"}:
            return None
        if chat.username:
            return f"https://t.me/{chat.username}/{msg_id}"
        return f"https://t.me/c/{str(chat.id).removeprefix('-100')}/{msg_id}"

    def _message(self, chat: Chat, m: Message, *, with_chat: bool = False) -> dict[str, Any]:
        out: dict[str, Any] = {"id": m.id, "date": m.date.astimezone(self.settings.tz).isoformat(timespec="minutes"),
                               "from": "me" if m.from_me else (m.sender or str(m.sender_id or "?"))}
        if with_chat:
            out["chat"] = {"id": chat.id, "name": chat.name}
        limit = self.settings.max_message_chars
        if m.text:
            out["text"] = m.text if len(m.text) <= limit else m.text[:limit] + f" […cut, {len(m.text)} chars]"
        if m.media:
            out["media"] = m.media
        if m.service:
            out["event"] = m.service
        if m.reply_to:
            out["reply_to"] = m.reply_to
        link = self._link(chat, m.id)
        if link:
            out["link"] = link
        return out

    def _messages(self, pairs: list[tuple[Chat, Message]], *, with_chat: bool = False) -> tuple[list, bool]:
        """Format messages until the result budget is spent. Returns (messages, truncated)."""
        out, size = [], 0
        for chat, m in pairs:
            item = self._message(chat, m, with_chat=with_chat)
            size += len(item.get("text", "")) + 100
            if out and size > self.settings.max_result_chars:
                return out, True
            out.append(item)
        return out, False

    @staticmethod
    def _limit(limit: int) -> int:
        return max(1, min(int(limit), MAX_LIMIT))

    # ---- tools -------------------------------------------------------------

    async def list_chats(self) -> dict[str, Any]:
        chats, missing = await self.allowed()
        result: dict[str, Any] = {"chats": [self._chat(c) for c in chats]}
        if not self.settings.allowed_chats:
            result["note"] = ("No chat is allowed on this server yet: the owner lists them in "
                              "TELEGRAM_MCP_ALLOWED_CHATS.")
        elif missing:
            result["not_found"] = missing
        return result

    async def read_messages(self, ref: int | str, limit: int = 30, before_id: int | None = None) -> dict[str, Any]:
        chat = await self.chat(ref)
        msgs = await self.backend.messages(chat.id, limit=self._limit(limit), offset_id=before_id or 0)
        items, truncated = self._messages([(chat, m) for m in msgs])  # newest first: a cut drops the oldest
        items.reverse()  # oldest first, as a conversation reads
        result: dict[str, Any] = {"chat": self._chat(chat), "messages": items}
        if items and (len(msgs) == self._limit(limit) or truncated):
            result["older_before_id"] = items[0]["id"]
        return result

    async def search_chat(self, ref: int | str, query: str, limit: int = 20) -> dict[str, Any]:
        query = query.strip()
        if not query:
            raise ReaderError("The query is empty.")
        chat = await self.chat(ref)
        msgs = await self.backend.messages(chat.id, limit=self._limit(limit), search=query)
        items, truncated = self._messages([(chat, m) for m in msgs])
        return {"chat": self._chat(chat), "results": items, **({"truncated": True} if truncated else {})}

    async def search_all(self, query: str, limit: int = 20) -> dict[str, Any]:
        """Search each allowed chat (never Telegram's global search, which covers every chat)."""
        query = query.strip()
        if not query:
            raise ReaderError("The query is empty.")
        limit = self._limit(limit)
        chats, _ = await self.allowed()
        found = await asyncio.gather(*(self.backend.messages(c.id, limit=limit, search=query) for c in chats),
                                     return_exceptions=True)
        pairs, failed = [], []
        for chat, result in zip(chats, found, strict=True):
            if isinstance(result, BaseException):
                log.warning("Search failed in chat %s: %s", chat.id, result)
                failed.append(chat.name)
            else:
                pairs.extend((chat, m) for m in result)
        newest = heapq.nlargest(limit, pairs, key=lambda p: p[1].date)
        items, truncated = self._messages(newest, with_chat=True)
        result: dict[str, Any] = {"searched_chats": len(chats), "results": items}
        if truncated:
            result["truncated"] = True
        if failed:
            result["failed_chats"] = failed
        return result

    async def message_context(self, ref: int | str, message_id: int, before: int = 5,
                              after: int = 5) -> dict[str, Any]:
        chat = await self.chat(ref)
        before, after = max(0, min(before, 50)), max(0, min(after, 50))
        older = await self.backend.messages(chat.id, limit=before, offset_id=message_id) if before else []
        newer = await self.backend.messages(chat.id, limit=after + 1, offset_id=message_id - 1, reverse=True)
        if not newer or newer[0].id != message_id:
            raise ReaderError(f"Message {message_id} not found in this chat.")
        ordered = list(reversed(older)) + newer
        items, truncated = self._messages([(chat, m) for m in ordered])
        for item in items:
            if item["id"] == message_id:
                item["target"] = True
        return {"chat": self._chat(chat), "messages": items, **({"truncated": True} if truncated else {})}
