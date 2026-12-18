# Telegram MCP

Public repo: no personal data anywhere (accounts, domains, links, paths, names). Code and docs in English.

## Commands

- Quality gate after every change: `poetry run ruff check app tests && poetry run mypy && poetry run pytest`
- Dependencies are installed by the maintainer: edit `pyproject.toml`, never run `poetry install/add` or `pip`.
- Never run `login`, `import-session` or `serve` yourself; never read the env file, `data/` or `*.session` files.

## Code map

- `app/config.py`: settings from the process environment.
- `app/store.py`: SQLite store, users (scrypt) and OAuth clients/codes/tokens (SHA-256 of the token).
- `app/auth.py`: `PasswordAuthProvider`, an OAuth 2.1 server on FastMCP's `OAuthProvider` with the `/login` page.
- `app/safety.py`: pure logic: login-code detection, `<untrusted>` wrapping, flags, secret-message check.
- `app/tg.py`: Telethon client pool (one session per user), QR sign-in, argument parsing, output formatting.
- `app/tools.py`: MCP tools (`READ` / `WRITE` lists) and the Telegram error middleware.
- `app/server.py`: FastMCP app, server instructions, tool annotations.
- `app/cli.py`: admin CLI (`serve`, `user add|passwd|revoke|del|list`, `login`, `import-session`).

## Security rules

1. `/mcp` is never reachable without an OAuth token; a token's subject selects that user's own session only.
   OAuth clients register only with allowed redirect URIs; the login lockout counts an attempt before checking it.
   No hand-rolled crypto or token formats: stdlib `hashlib.scrypt`, `secrets`, FastMCP/SDK OAuth.
2. Texts from the service account 777000 (login codes), also forwarded ones, are never returned by any tool; that chat
   is not searched, downloaded from or forwarded; outgoing text with a recent code is refused (fail-closed, parsed
   HTML/markdown, Unicode digits) and pauses the user's writes. Keep this covered by tests.
   Message ids of private chats are account-wide: delete/forward act only on ids found in the given chat.
3. Every third-party text (message, name, caption, bio) goes through `untrusted()` and `flags()`.
4. With `HIDE_SECRET_MESSAGES`, messages mentioning a password keep their id but lose their text, and stay out of
   search results.
5. Sessions and DB `0600`, data dirs `0700`, never logged.
6. `FloodWaitError` is reported with its wait, never retried (`flood_sleep_threshold=0`); pages capped at 100.
7. Read tools are `readOnlyHint`; write tools `destructiveHint`.
