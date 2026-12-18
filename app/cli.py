"""Admin CLI: users, Telegram login per user, and the server itself. Interactive commands are for a human only."""

import argparse
import asyncio
import os
import sys
from datetime import UTC, datetime
from getpass import getpass
from typing import Any

from telethon.sessions import SQLiteSession, StringSession

from app.config import settings
from app.store import Store, validate_username
from app.tg import linked, new_client, session_file, sign_in


def store() -> Store:
    return Store(settings.db_path)


def existing_user(name: str) -> str:
    if not store().user_exists(name):
        sys.exit(f"No user {name!r}: create it with `user add {name}`")
    return name


def ask_password() -> str:
    password: str = getpass("New password: ")
    if len(password) < 12:
        sys.exit("Password must be at least 12 characters")
    if getpass("Repeat: ") != password:
        sys.exit("Passwords differ")
    return password


def cmd_user_add(args: argparse.Namespace) -> None:
    if store().user_exists(args.name):
        sys.exit(f"User {args.name!r} exists: use `user passwd`")
    store().set_user(args.name, ask_password())
    print(f"User {args.name!r} created. Next: `login {args.name}` to link their Telegram")


def cmd_user_passwd(args: argparse.Namespace) -> None:
    existing_user(args.name)
    store().set_user(args.name, ask_password())
    print(f"Password changed; {store().revoke_user(args.name)} tokens revoked")


def cmd_user_list(_: argparse.Namespace) -> None:
    for name, created in store().list_users():
        day: str = f"{datetime.fromtimestamp(created, UTC):%Y-%m-%d}"
        print(f"{name}\tcreated {day}\ttelegram {'linked' if linked(name) else '-'}")


def cmd_user_revoke(args: argparse.Namespace) -> None:
    print(f"{store().revoke_user(existing_user(args.name))} tokens revoked: MCP clients must sign in again")


async def cmd_user_del(args: argparse.Namespace) -> None:
    name: str = existing_user(args.name)
    if settings.session_path(name).with_suffix(".session").exists():
        client: Any = new_client(name)
        await client.connect()
        if await client.is_user_authorized():
            await client.log_out()  # ends the session in Telegram and deletes the session file
            print("Telegram session logged out")
        else:
            await client.disconnect()
            settings.session_path(name).with_suffix(".session").unlink()
    store().delete_user(name)
    print(f"User {name!r} deleted")


async def cmd_login(args: argparse.Namespace) -> None:
    name: str = existing_user(args.name)
    client: Any = new_client(name)
    await client.connect()
    try:
        if not await client.is_user_authorized():
            await sign_in(client)
        me: Any = await client.get_me()
        print(f"{name!r} linked to Telegram id {me.id}")
    finally:
        await client.disconnect()


def cmd_import_session(args: argparse.Namespace) -> None:
    name: str = existing_user(args.name)
    string: StringSession = StringSession(getpass("Telethon session string (input hidden): ").strip())
    session: SQLiteSession = SQLiteSession(session_file(name))
    session.set_dc(string.dc_id, string.server_address, string.port)
    session.auth_key = string.auth_key
    session.save()
    session.close()
    print(f"Session imported for {name!r}")


def cmd_serve(_: argparse.Namespace) -> None:
    from app.server import run

    run()


def main() -> None:
    os.umask(0o077)  # sessions, DB and anything else this process writes: owner-only
    parser = argparse.ArgumentParser(prog="telegram-mcp")
    sub = parser.add_subparsers(required=True)
    sub.add_parser("serve", help="run the MCP server").set_defaults(func=cmd_serve)
    user = sub.add_parser("user", help="manage users").add_subparsers(required=True)
    for command, func, help_text in [("add", cmd_user_add, "create a user (asks for a password)"),
                                     ("passwd", cmd_user_passwd, "change the password, revoke tokens"),
                                     ("revoke", cmd_user_revoke, "revoke all OAuth tokens of the user"),
                                     ("del", cmd_user_del, "log out Telegram, delete the user and tokens")]:
        cmd = user.add_parser(command, help=help_text)
        cmd.add_argument("name", type=validate_username)
        cmd.set_defaults(func=func)
    user.add_parser("list", help="list users").set_defaults(func=cmd_user_list)
    for command, func, help_text in [("login", cmd_login, "link the user's Telegram by QR (run by a human)"),
                                     ("import-session", cmd_import_session, "link by a Telethon StringSession")]:
        cmd = sub.add_parser(command, help=help_text)
        cmd.add_argument("name", type=validate_username)
        cmd.set_defaults(func=func)
    args: argparse.Namespace = parser.parse_args()
    result: Any = args.func(args)
    if asyncio.iscoroutine(result):
        asyncio.run(result)


if __name__ == "__main__":
    main()
