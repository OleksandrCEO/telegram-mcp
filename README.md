# Telegram MCP

A self-hosted [MCP](https://modelcontextprotocol.io) server that gives Claude (or any remote MCP client) access to
your own Telegram account: read chats and channels, search, send, edit, delete, forward, react, join/leave, send and
download files.

- **Your account, your server.** It logs in as a regular Telegram user (MTProto via
  [Telethon](https://github.com/LonamiWebs/Telethon)) and runs on your own VPS behind HTTPS.
- **Several people, one server.** An admin creates users (e.g. family members); each user signs in with their own
  password and sees only their own Telegram account.
- **Standard OAuth.** Claude connects as a custom connector: it registers itself, sends you to the server's sign-in
  page, and gets a token. No token, no access.

New to servers? Follow **[DEPLOY.md](DEPLOY.md)**: a step-by-step guide from an empty VPS to a working connector.

## Tools

| Tool | What it does |
|---|---|
| `telegram_status` | Signed-in user and their Telegram account |
| `telegram_list_chats` | Dialogs with type, unread count, last message date; filter by type, folder, name, unread, archived |
| `telegram_read_chat` | Messages of a chat, newest first, paginated by `before_id` / `before_date` |
| `telegram_search_messages` | Full-text search in one chat or across all chats |
| `telegram_get_chat` | Profile of a user, group or channel (bio/description, member count) |
| `telegram_download_media` | Photo (as image) or file of a message, up to 20 MB |
| `telegram_send_message` | Send text, optionally as a reply (plain, markdown or HTML) |
| `telegram_send_file` | Send a file (base64), up to 20 MB, with caption |
| `telegram_edit_message` | Edit an own message |
| `telegram_delete_messages` | Delete messages, for everyone or only for you |
| `telegram_forward_messages` | Forward messages between chats |
| `telegram_react` | Set or remove a reaction |
| `telegram_join_chat` / `telegram_leave_chat` | Join by @username or invite link; leave a group or channel |
| `telegram_mark_read` | Mark a chat as read |

Read tools are annotated `readOnlyHint`; write tools `destructiveHint`, so Claude asks before each write.

## Security model

- **Auth.** OAuth 2.1 with PKCE and dynamic client registration (FastMCP). Clients may only redirect to allowed
  callback URLs (Claude and localhost by default), so a stranger cannot register a look-alike app that receives your
  sign-in. The sign-in page shows which app asks for access and where it returns; passwords are hashed with scrypt;
  10 failed attempts lock a username for 15 minutes. Tokens are random, stored only as SHA-256 hashes; access tokens
  live 1 hour, refresh tokens 30 days and rotate. Host and Origin headers are checked against `DOMAIN`.
- **Login codes.** Messages from Telegram's service account (777000) carry login codes: their text is never returned,
  forwards of them are hidden too, the chat cannot be searched, downloaded from or forwarded, and outgoing text (also
HTML/markdown, file names, text files, non-ASCII digits) containing a recent code is refused; after a refusal the
user's write tools pause for 10 minutes, so the refusal cannot be used to guess a code.
- **Secret-looking messages** (optional, on by default): messages that mention a password (`pass`, `парол`) are
  returned with their id but without text, are left out of search results, and cannot be downloaded or forwarded.
- **Prompt injection.** Every message text, name, caption and bio is wrapped in `<untrusted>…</untrusted>`, and
  messages that ask for codes, passwords or payments, or that address an AI, are flagged. The server instructions tell
  the model to treat them as data.
- **Sessions at rest.** One Telethon session per user in the data volume, files `0600`, directories `0700`, never
  logged. Whoever has a session file has the account: protect the server and its backups.
- **Rate limits.** A Telegram flood wait is reported with its duration, never slept through or retried.

## Configuration

Environment variables (see [.env.example](.env.example)):

| Variable | Meaning |
|---|---|
| `TELEGRAM_API_ID`, `TELEGRAM_API_HASH` | API keys from [my.telegram.org](https://my.telegram.org) → API development tools |
| `DOMAIN` | Public domain of the server (compose turns it into `PUBLIC_URL=https://<DOMAIN>`) |
| `HIDE_SECRET_MESSAGES` | `true` (default) hides messages mentioning a password |
| `ALLOWED_REDIRECT_URIS` | JSON list of OAuth callback patterns; default: Claude's callbacks, `http://localhost:*`, `http://127.0.0.1:*`. Add your client's callback to use another MCP client |
| `PUBLIC_URL`, `HOST`, `PORT`, `DATA_DIR` | Set by compose / the image; change only for a custom setup |

## Admin commands

Run on the server, in the project folder:

```bash
docker compose exec telegram-mcp python -m app.cli user add alice
```

| Command | What it does |
|---|---|
| `user add <name>` | Create a user (asks for a password, 12+ characters) |
| `user list` | Users and whether their Telegram is linked |
| `login <name>` | Link the user's Telegram: shows a QR code to scan in Telegram → Settings → Devices → Link Desktop Device |
| `import-session <name>` | Link with an existing Telethon `StringSession` instead of QR |
| `user passwd <name>` | Change the password and sign out all their MCP clients |
| `user revoke <name>` | Sign out all their MCP clients |
| `user del <name>` | Log the Telegram session out, delete the user and their tokens |

`login` and `import-session` are interactive and meant for a human at the terminal.

## Connect Claude

Claude → Settings → Connectors → **Add custom connector** → URL `https://<your-domain>/mcp` → Connect. A browser tab
opens the server's sign-in page: enter your username and password. Done: the Telegram tools appear in Claude.

Any other MCP client with OAuth support connects the same way; if its callback is not on localhost, add it to
`ALLOWED_REDIRECT_URIS`.

## Development

Python 3.13+ and [Poetry](https://python-poetry.org):

```bash
poetry install
```

```bash
poetry run ruff check app tests && poetry run mypy && poetry run pytest
```

Run locally (variables from your shell, data in `./data`):

```bash
TELEGRAM_API_ID=... TELEGRAM_API_HASH=... poetry run python -m app.cli serve
```
