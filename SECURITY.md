# Security policy

This server gives an AI assistant read access to some of a Telegram account's chats, from a session
that can do everything the account can. Security reports are welcome and taken seriously.

## Reporting a vulnerability

Please **don't open a public issue**. Use GitHub's private reporting instead: the repository's
**Security** tab → **Report a vulnerability**.

Include what an attacker can do, the steps to reproduce, and the version or commit. You should get
a first answer within a week.

## In scope

- Reading a chat that is not in `ALLOWED_CHATS`, or learning whether such a chat exists.
- Any change on the account: sending, editing, deleting, forwarding, joining, marking as read,
  appearing online. In particular, a request outside `ALLOWED_REQUESTS` getting through the guard.
- Messages, the session string, the API hash or OAuth tokens written to disk or to the logs.
- Bypassing the OAuth login, the lockout, the redirect URI allow-list, the token checks or the
  `/mcp` IP filter.
- A message or request that crashes, hangs or exhausts the server.

## Out of scope

- Someone who already has the session string: it is a full Telegram login by design (see README).
- Vulnerabilities in Telegram, Telethon, the MCP SDK or the MCP clients (report them upstream).
- A model following instructions written in a message when the user approved the resulting action.
