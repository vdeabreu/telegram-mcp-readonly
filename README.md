# telegram-mcp-readonly

A self-hosted [MCP](https://modelcontextprotocol.io) server that lets Claude (claude.ai, the desktop
and mobile apps, Claude Code) **read and search a few Telegram chats you choose, and nothing else**.

- **Read only, by construction.** No tool sends, edits, deletes or forwards, and the code to do it
  is not there. On top of that, the Telegram client refuses every request that is not on a short
  list of reading requests (`ALLOWED_REQUESTS` in `telegram.py`), before it leaves the process.
- **Nothing is marked as read.** Your unread counters and the others' "seen" ticks don't move,
  and the server never shows you as online.
- **Only the chats you list.** `TELEGRAM_MCP_ALLOWED_CHATS` is required to see anything: empty, no
  chat is readable. Other chats are refused with the same message as chats that don't exist, and
  "search everywhere" searches the allowed chats one by one, never Telegram's global search.
- **No copy of your messages.** Messages are read from Telegram on each request and never written
  to disk; the logs record which tool ran and how many messages it returned, never their text.
- **The same protection as a Claude connector should have:** OAuth login with your password for
  claude.ai and the apps, a static token for Claude Code, and `/mcp` limited to Anthropic's IP
  ranges by default.

## Tools

| Tool | What it does |
|---|---|
| `list_chats` | The allowed chats: id, type, unread count, last activity. |
| `read_messages` | The latest messages of a chat, oldest first, with paging (`before_id`). |
| `search_chat` | Search one chat. |
| `search_all` | Search every allowed chat at once, newest first. |
| `message_context` | The messages around one message (e.g. a search hit). |

Messages come with their date (in `TELEGRAM_MCP_TIMEZONE`), author (`"me"` for yours), text, the
kind of attachment if any (attachments are never downloaded), the id they reply to, and a
`t.me` link for channels and supergroups.

## What it doesn't protect against

The Telegram session that the server keeps is a full login to your account, like Telegram
Desktop's: **anyone who gets the session string can do everything you can**, with another client.
The read-only guarantees above are about this server, not about the session.

- Keep `secrets/session` at mode 0600, outside any repository and backup you share.
- The session appears in Telegram > Settings > Devices as **telegram-mcp-readonly**. Terminate it
  there to cut access at once; run `login` again to make a new one.
- Messages in the allowed chats are written by other people. A message can try to give Claude
  instructions (prompt injection). The server tells Claude to treat messages as data, but if Claude
  has other connectors (email, notes...), keep an eye on what it does after reading a chat.

## Setup (Docker)

You need a server with Docker and an HTTPS reverse proxy (Apache, nginx or Caddy).

1. **Create a Telegram API application** at <https://my.telegram.org> > *API development tools*.
   Note the `api_id` and `api_hash`.

2. **Configure:**
   ```sh
   git clone https://github.com/vdeabreu/telegram-mcp-readonly && cd telegram-mcp-readonly
   cp deploy/env.example .env        # set TELEGRAM_MCP_API_ID and TELEGRAM_MCP_PUBLIC_URL
   docker compose build
   # Compose mounts every secret file, so all four must exist (mode 0600) before any command.
   mkdir -p secrets state && chmod 700 secrets
   (umask 077; touch secrets/api_hash secrets/session secrets/token secrets/password_hash)
   read -rs -p "api_hash: " h && printf '%s' "$h" > secrets/api_hash; unset h; echo
   docker run --rm telegram-mcp-readonly:local gen-token > secrets/token
   docker run --rm -it -u "$(id -u):$(id -g)" -v "$PWD/secrets:/out" --entrypoint sh \
     telegram-mcp-readonly:local -c 'telegram-mcp-readonly hash-password > /out/password_hash'
   ```
   `hash-password` asks for the password you will type when connecting claude.ai (20 characters
   or more, e.g. `openssl rand -base64 30`); only its scrypt hash is saved.

3. **Sign in to Telegram** (phone number, the code Telegram sends, then your two-step
   verification password if you have one). The session string goes to stdout, straight into the
   secret file:
   ```sh
   (umask 077; docker compose run --rm -T telegram-mcp-readonly login > secrets/session)
   ```

4. **Choose the chats.** List them with their ids, then put the ids (or public `@usernames`) in
   `TELEGRAM_MCP_ALLOWED_CHATS` in `.env`:
   ```sh
   docker compose run --rm telegram-mcp-readonly dialogs
   docker compose run --rm telegram-mcp-readonly check     # shows what will be readable
   ```

5. **Start it and put the reverse proxy in front:**
   ```sh
   docker compose up -d --build
   ```
   `deploy/apache.conf`, `deploy/nginx.conf` and `deploy/Caddyfile` are ready to adapt. Keep the
   `/mcp` IP rule: it is the same list as `TELEGRAM_MCP_MCP_ALLOWED_IPS`.

6. **Connect Claude.** claude.ai > Settings > Connectors > *Add custom connector*, URL
   `https://telegram.example.com/mcp`, then *Connect* and type your password. For Claude Code:
   ```sh
   claude mcp add --transport http telegram https://telegram.example.com/mcp \
     --header "Authorization: Bearer $(cat secrets/token)"
   ```
   (Claude Code's address must be in `TELEGRAM_MCP_MCP_ALLOWED_IPS` and in the proxy rule.)

To change the allowed chats, edit `.env` and run `docker compose up -d`.

## Configuration

Every setting is an environment variable; see [`deploy/env.example`](deploy/env.example). Secrets
also accept a `_FILE` variant (Docker secrets, systemd credentials).

## Development

```sh
python -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/pytest -q && .venv/bin/ruff check .
```

The tests run without Telegram: a fake backend stands for it, and the guard tests run Telethon's
own reading code against a fake network to check that it only sends allowed requests.

## License

MIT
