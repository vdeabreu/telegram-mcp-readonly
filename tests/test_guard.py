"""The read-only guarantees: no writing request can leave the process, and the code never calls one."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import anyio
import pytest
from telethon import TelegramClient
from telethon.tl import functions, types

from telegram_mcp_readonly.config import Settings
from telegram_mcp_readonly.telegram import ALLOWED_REQUESTS, GuardedClient, ReadOnlyViolation, new_client

SRC = Path(__file__).parent.parent / "src" / "telegram_mcp_readonly"
PEER = types.InputPeerSelf()


def _client() -> GuardedClient:
    client = new_client(Settings(api_id=1, api_hash="0" * 32))
    assert isinstance(client, GuardedClient)
    return client


@pytest.mark.parametrize("request_", [
    functions.messages.SendMessageRequest(peer=PEER, message="hi"),
    functions.messages.ReadHistoryRequest(peer=PEER, max_id=0),
    functions.channels.ReadHistoryRequest(channel=types.InputChannelEmpty(), max_id=0),
    functions.messages.ReadMentionsRequest(peer=PEER),
    functions.messages.ReadReactionsRequest(peer=PEER),
    functions.messages.EditMessageRequest(peer=PEER, id=1, message="x"),
    functions.messages.DeleteMessagesRequest(id=[1]),
    functions.messages.ForwardMessagesRequest(from_peer=PEER, id=[1], to_peer=PEER),
    functions.messages.SetTypingRequest(peer=PEER, action=types.SendMessageTypingAction()),
    functions.account.UpdateStatusRequest(offline=False),
    functions.channels.JoinChannelRequest(channel=types.InputChannelEmpty()),
    functions.auth.LogOutRequest(),
    functions.account.GetAuthorizationsRequest(),  # reads, but not needed: refused too
    functions.upload.GetFileRequest(location=types.InputPeerPhotoFileLocation(peer=PEER, photo_id=1), offset=0,
                                    limit=1024),
])
def test_guard_blocks_requests_not_on_the_list(monkeypatch, request_):
    sent = []

    async def fake_call(self, sender, request, ordered=False, flood_sleep_threshold=None):
        sent.append(request)

    monkeypatch.setattr(TelegramClient, "_call", fake_call)
    client = _client()
    with pytest.raises(ReadOnlyViolation):
        anyio.run(client, request_)
    with pytest.raises(ReadOnlyViolation):  # hidden in a batch
        anyio.run(client, [functions.help.GetConfigRequest(), request_])
    assert sent == []


def test_guard_lets_reading_requests_through(monkeypatch):
    sent = []

    async def fake_call(self, sender, request, ordered=False, flood_sleep_threshold=None):
        sent.append(request)
        return "ok"

    monkeypatch.setattr(TelegramClient, "_call", fake_call)
    request = functions.messages.GetHistoryRequest(peer=PEER, offset_id=0, offset_date=None, add_offset=0,
                                                   limit=10, max_id=0, min_id=0, hash=0)
    assert anyio.run(_client(), request) == "ok" and sent == [request]


def test_allowed_requests_are_all_reads():
    writing = re.compile(r"Send|Read(?!s)|Edit|Delete|Forward|Update|Join|Leave|Set|Save|Upload|Import|Export|"
                         r"Install|Toggle|Report|Block|Pin(?!g)|Accept|Invite|Create|Migrate|Reset|Confirm|Sign|LogOut")
    names = sorted(r.__name__ for r in ALLOWED_REQUESTS)
    assert all(n.startswith(("Get", "Ping", "Search", "Resolve")) for n in names), names
    assert not [n for n in names if writing.search(n)]


def test_client_does_not_receive_updates():
    assert _client()._no_updates is True


# Telethon methods that send, change or mark something. None may be called by this package.
FORBIDDEN_METHODS = re.compile(
    r"^(send_\w*|edit_\w*|delete_\w*|forward_\w*|pin_message|unpin_message|mark_\w*|kick_participant|"
    r"action|download_\w*|upload_file|log_out|catch_up|add_event_handler|on|conversation|"
    r"inline_query|set_receive_updates|edit_folder|edit_admin|edit_permissions)$")


def _attributes(path: Path) -> list[str]:
    return [node.attr for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
            if isinstance(node, ast.Attribute)]


def _method_calls(path: Path) -> list[str]:
    return [node.func.attr for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)]


def test_source_never_calls_a_writing_method():
    for path in SRC.glob("*.py"):
        used = [a for a in _method_calls(path) if FORBIDDEN_METHODS.match(a)]
        assert not used, f"{path.name} uses {used}"


def test_source_names_no_request_outside_the_list():
    allowed = {r.__name__ for r in ALLOWED_REQUESTS}
    for path in SRC.glob("*.py"):
        requests = {a for a in _attributes(path) if a.endswith("Request")}
        assert requests <= allowed, f"{path.name} names {requests - allowed}"


def test_telethon_reading_methods_only_send_allowed_requests(monkeypatch):
    """Runs Telethon's own iter_dialogs / iter_messages code against a fake network: every request
    they build must pass the guard (else the server would fail in production)."""
    sent = []

    async def fake_call(self, sender, request, ordered=False, flood_sleep_threshold=None):
        sent.append(type(request).__name__)
        if isinstance(request, functions.messages.GetDialogsRequest):
            return types.messages.Dialogs(dialogs=[], messages=[], chats=[], users=[])
        return types.messages.Messages(messages=[], chats=[], users=[], topics=[])

    monkeypatch.setattr(TelegramClient, "_call", fake_call)
    client = _client()
    peer = types.InputPeerChannel(channel_id=1, access_hash=2)

    async def scenario():
        assert [d async for d in client.iter_dialogs()] == []
        assert [m async for m in client.iter_messages(peer, limit=10)] == []
        assert [m async for m in client.iter_messages(peer, limit=10, offset_id=50)] == []
        assert [m async for m in client.iter_messages(peer, limit=5, offset_id=9, reverse=True)] == []
        assert [m async for m in client.iter_messages(peer, limit=10, search="noël")] == []

    anyio.run(scenario)
    assert set(sent) == {"GetDialogsRequest", "GetHistoryRequest", "SearchRequest"}
