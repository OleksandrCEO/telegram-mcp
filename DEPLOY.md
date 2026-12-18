# Deploy guide (no server experience needed)

This guide takes you from nothing to Claude reading your Telegram. It takes about 30–45 minutes. You need:

- a credit card for a small server (about €4–6 per month);
- a domain name you control (from any registrar; a subdomain of a domain you already own is fine);
- Telegram on your phone;
- a computer with a terminal (macOS / Linux: the Terminal app; Windows 10/11: PowerShell).

Every command below is one line: copy it, paste it into the terminal, press Enter. Text in `<angle brackets>` is
something you replace with your own value (without the brackets).

---

## 1. Rent a server (VPS)

Any provider with a plain Linux VPS works, for example **Hetzner Cloud**, **OVHcloud VPS** or **Contabo VPS**. Pick:

- **Image / OS:** Ubuntu 24.04 LTS
- **Size:** the smallest plan is enough (1 vCPU, 1–2 GB RAM)
- **Location:** any, ideally near you
- **Authentication:** SSH key if the provider offers it (recommended), otherwise a root password

### SSH key (recommended)

On your computer, create a key once (press Enter at every question):

```bash
ssh-keygen -t ed25519
```

Show the public key and paste it into the provider's "SSH key" field when creating the server:

```bash
cat ~/.ssh/id_ed25519.pub
```

On Windows PowerShell use `type $env:USERPROFILE\.ssh\id_ed25519.pub` instead.

When the server is ready, note its **IPv4 address** (e.g. `203.0.113.10`) from the provider's panel.

## 2. Point your domain at the server

In your domain registrar's DNS settings, add a record:

| Type | Name | Value |
|---|---|---|
| `A` | `tg` (or any subdomain you like) | your server's IPv4 address |

Your server's address is then `tg.<your-domain>` — this guide calls it `<DOMAIN>`. DNS changes can take a few minutes
(rarely up to an hour). Check from your computer:

```bash
ping -c 3 <DOMAIN>
```

It should show your server's IP. On Windows use `ping <DOMAIN>`.

## 3. Log in to the server

```bash
ssh root@<server-ip>
```

Answer `yes` to the fingerprint question the first time. You are now typing commands on the server.

## 4. Prepare the server

Update the system:

```bash
apt update && apt upgrade -y
```

Install Docker, the Compose plugin, git and automatic security updates:

```bash
apt install -y docker.io docker-compose-v2 git unattended-upgrades
```

Turn on the firewall and allow only SSH and web traffic:

```bash
ufw allow OpenSSH && ufw allow 80/tcp && ufw allow 443 && ufw --force enable
```

Some providers (e.g. Hetzner Cloud Firewall, OVH Network Firewall) also have a firewall in their web panel: if you
enabled one there, allow ports 22, 80 and 443 in it as well.

## 5. Get Telegram API keys

1. Open [my.telegram.org](https://my.telegram.org) and log in with your phone number (the code arrives in Telegram).
2. Click **API development tools**.
3. Fill in the form: any app title and short name (e.g. `mcp-server`), platform **Desktop**. Submit.
4. Keep the page open: you need **App api_id** (a number) and **App api_hash** (a long string).

Keep the api_hash private, like a password.

## 6. Download and configure the server

Download the code (use the URL of this repository):

```bash
git clone <repository-url> telegram-mcp && cd telegram-mcp
```

Create your settings file from the example:

```bash
cp .env.example .env && chmod 600 .env
```

Edit it:

```bash
nano .env
```

Fill in `TELEGRAM_API_ID`, `TELEGRAM_API_HASH` and `DOMAIN` (just the domain, e.g. `tg.example.com`, no `https://`).
Save with **Ctrl+O**, Enter, and exit with **Ctrl+X**.

## 7. Start it

```bash
docker compose up -d --build
```

The first start takes a few minutes. Check that both services are running:

```bash
docker compose ps
```

Open `https://<DOMAIN>/.well-known/oauth-authorization-server` in your browser: a page of JSON text means the server and
its HTTPS certificate work.

## 8. Create a user and link Telegram

Create a user (lowercase letters, digits, `_` or `-`). It asks for a password twice (12+ characters; typing shows
nothing, that is normal):

```bash
docker compose exec telegram-mcp python -m app.cli user add <name>
```

Link that user's Telegram account:

```bash
docker compose exec telegram-mcp python -m app.cli login <name>
```

A QR code appears in the terminal. On the phone of the person whose account it is: **Telegram → Settings → Devices →
Link Desktop Device**, and scan it. If the account has a cloud password (2FA), the terminal asks for it: let the
account owner type it. If the QR code looks broken, make the terminal window wider or zoom out, and run the command
again.

Repeat both commands for every family member. Check the result:

```bash
docker compose exec telegram-mcp python -m app.cli user list
```

## 9. Connect Claude

In Claude (web or desktop app): **Settings → Connectors → Add custom connector**.

- Name: `Telegram`
- URL: `https://<DOMAIN>/mcp`

Click **Connect**. A sign-in page from your server opens: enter the username and password from step 8. The Telegram
tools are now available in Claude, also in the mobile apps on the same Claude account.

Each family member connects their own Claude account with their own username and password.

---

## Everyday tasks

All commands run on the server inside the `telegram-mcp` folder (`cd ~/telegram-mcp` after logging in).

**Update to the latest version:**

```bash
git pull && docker compose up -d --build
```

**See the logs** (Ctrl+C to stop watching):

```bash
docker compose logs -f telegram-mcp
```

**Change a password** (also signs that user out of Claude; they connect again):

```bash
docker compose exec telegram-mcp python -m app.cli user passwd <name>
```

**Sign a user out of all MCP clients** (e.g. a lost laptop):

```bash
docker compose exec telegram-mcp python -m app.cli user revoke <name>
```

**Remove a user** (also logs their Telegram session out):

```bash
docker compose exec telegram-mcp python -m app.cli user del <name>
```

**Restart:**

```bash
docker compose restart
```

**Backup** of users and Telegram sessions into `telegram-backup.tar` (store it encrypted and private: it gives full
access to the linked Telegram accounts):

```bash
docker run --rm -v telegram-mcp_telegram-data:/data -v "$PWD":/backup alpine tar cf /backup/telegram-backup.tar -C /data .
```

The server also appears in each account's **Telegram → Settings → Devices**; ending that session there cuts the
server off immediately.

## Troubleshooting

| Symptom | What to check |
|---|---|
| Browser can't open `https://<DOMAIN>` | `ping <DOMAIN>` shows the server IP; ports 80/443 open in `ufw` and the provider's firewall; `docker compose logs caddy` |
| Certificate error | DNS must point at the server *before* the first start; then `docker compose restart caddy` |
| Claude says it cannot connect | URL ends with `/mcp`; `DOMAIN` in `.env` matches exactly; `docker compose logs telegram-mcp` |
| "Telegram is not linked" in Claude | Run `login <name>` for that user (step 8) |
| "Too many failed attempts" | Wait 15 minutes, or reset the password with `user passwd` |
| "Telegram rate limit: wait N s" | Telegram throttles the account: wait that long, nothing is broken |
| QR code never accepted | Update Telegram on the phone; try again, the code refreshes every 30 s |

## If you already run a reverse proxy

`compose.yaml` ships Caddy for automatic HTTPS. If the server already has nginx, Traefik or another Caddy: delete the
`caddy` service (and its volume) from `compose.yaml`, publish the app on localhost only by adding to `telegram-mcp`:

```yaml
    ports:
      - "127.0.0.1:8000:8000"
```

and proxy `https://<DOMAIN>` to `http://127.0.0.1:8000`, passing the original `Host` header. The server accepts only
requests for `<DOMAIN>`.
