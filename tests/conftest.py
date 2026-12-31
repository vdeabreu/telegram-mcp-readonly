from __future__ import annotations

import socket
import threading
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import uvicorn

from telegram_mcp_readonly import auth
from telegram_mcp_readonly.auth import hash_password
from telegram_mcp_readonly.config import Settings
from telegram_mcp_readonly.reader import Reader
from telegram_mcp_readonly.server import build_app
from telegram_mcp_readonly.telegram import Chat, Message

TOKEN = "t" * 48
PASSWORD = "correct horse battery staple"
PASSWORD_HASH = hash_password(PASSWORD, n=2**10)  # cheap parameters for tests

FAMILY, NEWS, SECRET, BOB = -1001111, -1002222, -1009999, 4242
T0 = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)


class FakeBackend:
    """Telegram in memory, with the same semantics as TelethonBackend. Records every chat read."""

    def __init__(self) -> None:
        self.chats = [
            Chat(FAMILY, "Famille", "supergroup", None, 2, T0),
            Chat(NEWS, "Dev News", "channel", "devnews", 0, T0),
            Chat(SECRET, "Secret", "group", None, 5, T0),
            Chat(BOB, "Bob", "user", "bob_b", 0, T0),
        ]
        self.store: dict[int, list[Message]] = {c.id: [] for c in self.chats}
        texts = {
            FAMILY: ["Bonjour à tous", "Le repas de Noël est chez mamie", "Qui apporte le dessert ?",
                     "Moi, une bûche", "Parfait, merci", "Rendez-vous à midi"],
            NEWS: ["Release 2.0 is out", "Noël sale on hosting", "Security fix released"],
            SECRET: ["Le code du coffre est 1234", "Noël secret"],
            BOB: ["Salut, tu viens à Noël ?"],
        }
        for chat_id, lines in texts.items():
            for i, text in enumerate(lines, start=1):
                self.store[chat_id].append(Message(
                    chat_id=chat_id, id=i, date=T0 + timedelta(hours=i, minutes=chat_id % 7), sender_id=7,
                    sender="Alice", from_me=(i == 4), text=text, media=None, reply_to=None, service=None))
        self.reads: list[int] = []
        self.resolved: list[str] = []
        self.limits: list[int] = []

    async def dialogs(self) -> list[Chat]:
        return list(self.chats)

    async def resolve_username(self, username: str) -> int | None:
        self.resolved.append(username)
        return next((c.id for c in self.chats if c.username == username), None)

    async def messages(self, chat_id, *, limit, offset_id=0, search=None, reverse=False):
        self.reads.append(chat_id)
        self.limits.append(limit)
        msgs = sorted(self.store[chat_id], key=lambda m: m.id)
        if search:
            msgs = [m for m in msgs if search.casefold() in m.text.casefold()]
        if reverse:
            return [m for m in msgs if m.id > offset_id][:limit]
        msgs = [m for m in reversed(msgs) if not offset_id or m.id < offset_id]
        return msgs[:limit]


@pytest.fixture
def backend() -> FakeBackend:
    return FakeBackend()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(api_id=1, api_hash="h", session="s", allowed_chats=(FAMILY, "devnews"),
                    timezone="Europe/Paris", public_url="http://localhost", token=TOKEN,
                    password_hash=PASSWORD_HASH, state_dir=tmp_path / "state")


@pytest.fixture
def reader(settings: Settings, backend: FakeBackend) -> Reader:
    return Reader(settings, backend)


@pytest.fixture(autouse=True)
def no_login_delay(monkeypatch):
    monkeypatch.setattr(auth, "WRONG_PASSWORD_DELAY", 0)


@contextmanager
def run_server(settings: Settings, backend: FakeBackend, **overrides):
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    # The issuer must match the address the test client uses.
    settings = Settings(**{**settings.__dict__, "public_url": f"http://127.0.0.1:{port}", **overrides})
    # Like production: uvicorn trusts X-Forwarded-For from 127.0.0.1 (the reverse proxy).
    server = uvicorn.Server(uvicorn.Config(build_app(settings, Reader(settings, backend)), host="127.0.0.1",
                                           port=port, log_level="warning", proxy_headers=True,
                                           forwarded_allow_ips="127.0.0.1"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=5)


@pytest.fixture
def live_server(settings: Settings, backend: FakeBackend):
    with run_server(settings, backend) as url:
        yield url
