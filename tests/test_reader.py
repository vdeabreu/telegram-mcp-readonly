from __future__ import annotations

from dataclasses import replace

import anyio
import pytest

from telegram_mcp_readonly.reader import Reader, ReaderError

from .conftest import BOB, FAMILY, NEWS, SECRET


def run(coro_fn, *args):
    return anyio.run(coro_fn, *args)


def test_list_chats_shows_only_allowed(reader):
    chats = run(reader.list_chats)["chats"]
    assert [c["id"] for c in chats] == [FAMILY, NEWS]
    assert chats[1]["username"] == "@devnews" and chats[0]["unread"] == 2
    assert chats[0]["last_message"].endswith("+01:00")  # Europe/Paris


def test_empty_allow_list_reads_nothing(settings, backend):
    reader = Reader(replace(settings, allowed_chats=()), backend)
    result = run(reader.list_chats)
    assert result["chats"] == [] and "ALLOWED_CHATS" in result["note"]
    assert run(reader.search_all, "Noël")["results"] == []
    for chat in (FAMILY, SECRET, "Famille"):
        with pytest.raises(ReaderError):
            run(reader.read_messages, chat)
    assert backend.reads == []


@pytest.mark.parametrize("ref", [SECRET, str(SECRET), "Secret", "secret", BOB, "@bob_b", "Bob", "-100", "123"])
def test_other_chats_are_refused_like_unknown_ones(reader, backend, ref):
    with pytest.raises(ReaderError, match="not one of the chats this server may read"):
        run(reader.read_messages, ref)
    with pytest.raises(ReaderError):
        run(reader.search_chat, ref, "Noël")
    with pytest.raises(ReaderError):
        run(reader.message_context, ref, 1)
    assert backend.reads == []


@pytest.mark.parametrize("ref", [FAMILY, str(FAMILY), "Famille", "famille", " Famille "])
def test_allowed_chat_by_id_or_name(reader, ref):
    assert run(reader.chat, ref).id == FAMILY


def test_username_entries(reader):
    assert run(reader.chat, "@devnews").id == NEWS
    assert run(reader.chat, "@DevNews").id == NEWS


def test_username_not_in_dialogs_is_resolved_once(settings, backend):
    reader = Reader(replace(settings, allowed_chats=("ghost_channel",)), backend)
    assert run(reader.list_chats)["not_found"] == ["@ghost_channel"]
    run(reader.list_chats)
    assert backend.resolved == ["ghost_channel"]


def test_read_messages_oldest_first_with_paging(reader):
    page = run(reader.read_messages, FAMILY, 3)
    assert [m["id"] for m in page["messages"]] == [4, 5, 6]
    assert page["older_before_id"] == 4
    assert page["messages"][0]["from"] == "me" and page["messages"][1]["from"] == "Alice"
    older = run(reader.read_messages, FAMILY, 3, page["older_before_id"])
    assert [m["id"] for m in older["messages"]] == [1, 2, 3]


def test_links_only_for_channels_and_supergroups(reader):
    assert run(reader.read_messages, FAMILY, 1)["messages"][0]["link"] == "https://t.me/c/1111/6"
    assert run(reader.read_messages, NEWS, 1)["messages"][0]["link"] == "https://t.me/devnews/3"


def test_search_chat(reader, backend):
    results = run(reader.search_chat, FAMILY, "noël")["results"]
    assert [m["id"] for m in results] == [2]
    assert backend.reads == [FAMILY]
    with pytest.raises(ReaderError, match="empty"):
        run(reader.search_chat, FAMILY, "  ")


def test_search_all_never_touches_other_chats(reader, backend):
    result = run(reader.search_all, "Noël")
    assert result["searched_chats"] == 2
    assert {r["chat"]["id"] for r in result["results"]} == {FAMILY, NEWS}
    assert "coffre" not in str(result) and "Salut" not in str(result)
    assert set(backend.reads) == {FAMILY, NEWS}


def test_search_all_survives_one_failing_chat(reader, backend):
    original = backend.messages

    async def flaky(chat_id, **kw):
        if chat_id == NEWS:
            raise RuntimeError("boom")
        return await original(chat_id, **kw)

    backend.messages = flaky
    result = run(reader.search_all, "Noël")
    assert result["failed_chats"] == ["Dev News"] and len(result["results"]) == 1


def test_message_context(reader):
    result = run(reader.message_context, FAMILY, 3, 2, 1)
    assert [m["id"] for m in result["messages"]] == [1, 2, 3, 4]
    assert [m.get("target", False) for m in result["messages"]] == [False, False, True, False]
    with pytest.raises(ReaderError, match="not found"):
        run(reader.message_context, FAMILY, 99)


def test_long_messages_and_results_are_cut(settings, backend):
    backend.store[FAMILY][0] = replace(backend.store[FAMILY][0], text="x" * 10_000)
    reader = Reader(replace(settings, max_message_chars=100, max_result_chars=350), backend)
    result = run(reader.read_messages, FAMILY, 6)
    assert len(result["messages"]) < 6 and result["messages"][-1]["id"] == 6  # the newest are kept
    one = run(reader.message_context, FAMILY, 1, 0, 0)["messages"][0]["text"]
    assert one.startswith("x" * 100) and "cut, 10000 chars" in one


def test_limits_are_clamped(reader, backend):
    run(reader.read_messages, FAMILY, 10_000)
    run(reader.read_messages, FAMILY, -5)
    run(reader.message_context, FAMILY, 3, 500, 500)
    assert backend.limits == [100, 1, 50, 51]


def test_empty_reference_never_matches_a_nameless_chat(settings, backend):
    backend.chats.append(type(backend.chats[0])(-1003333, "", "supergroup", None, 0, None))  # deleted account
    reader = Reader(replace(settings, allowed_chats=(FAMILY, -1003333)), backend)
    for ref in ("", "  "):
        with pytest.raises(ReaderError, match="No chat given"):
            run(reader.read_messages, ref)
