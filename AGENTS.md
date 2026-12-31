# AGENTS.md

Notes for coding agents (and humans) working on this repository. The README covers
what the project does and how to set it up; this file covers what to keep in mind
when changing it.

## Layout

- `src/telegram_mcp_readonly/telegram.py`: the only code that talks to Telegram.
  `GuardedClient` (a Telethon `TelegramClient` whose `_call` refuses any request
  outside `ALLOWED_REQUESTS`) and `TelethonBackend` (dialogs, messages, plain
  dataclasses out). It overrides Telethon's private `_call`: check it again when
  bumping Telethon (pinned `<2`, 2.x is a different API).
- `src/telegram_mcp_readonly/reader.py`: `Reader`, the allow-list of chats and
  the formatting for the model. Every tool goes through `Reader.chat()`.
- `src/telegram_mcp_readonly/server.py`: the five MCP tools, the `/mcp` IP filter,
  and the command line (`serve`, `stdio`, `login`, `dialogs`, `check`, ...).
- `src/telegram_mcp_readonly/auth.py`, `config.py`: copied from obsidian-memory-mcp
  (single-user OAuth, static token, settings). A security fix in one probably
  applies to the other, and to proton-mcp / bring-mcp / menu-mcp.

## Commands

```bash
pip install -e ".[dev]"
pytest
ruff check .
docker build -t telegram-mcp-readonly .
```

Tests never reach Telegram: `tests/conftest.py` has a `FakeBackend` with the same
semantics as `TelethonBackend`, and `tests/test_guard.py` runs Telethon's own
reading code against a fake network.

## Invariants: don't break these

- **Read only, twice.** No code calls a Telethon method that sends, edits,
  deletes, forwards, downloads or marks as read (`test_source_never_calls_a_writing_method`),
  and `ALLOWED_REQUESTS` only lists reading requests (`Get*`, `Search*`,
  `Resolve*`, `Ping*`). Adding a request there needs a reason in the comment
  next to it, and never one that marks anything as read or sets the online status.
- **The unguarded client is for `login` only.** Signing in needs `auth.*`
  requests; nothing else may use `new_client(..., guarded=False)`.
- **Empty `ALLOWED_CHATS` means nothing.** Never fall back to "all chats".
  A chat that is not allowed gets the same error as one that doesn't exist.
- **`search_all` searches allowed chats one by one**, never
  `messages.SearchGlobal` (it would read every chat, then filter).
- **Nothing on disk, nothing in the logs.** The session is a `StringSession`
  held in memory; `state/` only holds OAuth token hashes. The audit log records
  tool names, chat ids, query sizes and result counts, never message text or
  query words.
- **Messages are untrusted.** Other people write them: keep the instructions
  telling the model to treat them as data.
- **Remote hardening** as in obsidian-memory-mcp: loopback listen unless
  `ALLOW_NON_LOOPBACK_LISTEN=true`, `/mcp` limited to Anthropic's ranges,
  claude.ai redirect URIs only, 20+ character password.

## Conventions

- The repository stays generic: `example.com` domains, no real host names, IPs,
  chat ids or account details in code, docs, tests or commit messages.
- English for code, docs and commit messages.
