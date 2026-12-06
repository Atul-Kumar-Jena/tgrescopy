# tgvault

An owner-only Telegram **control bot** that drives **your own userbot account** to inspect and download
messages from **your own channels and groups**, including private ones.

```
You ──(bot chat)──► tgvault-control bot ──► userbot (your account) ──► your channels
                     │  owner-only buttons     │  login: phone → code → 2FA
                     │  stats, browse, confirm │  reads history, downloads media
                     ▼                         ▼
                  SQLite (chats, jobs)     encrypted session string
```

## What it does

1. **Login the userbot from chat.** `/login` asks for your phone number, the code Telegram sends you, and your
   2FA password if you have one. The resulting session is encrypted at rest with `SESSION_ENCRYPTION_KEY`.
2. **Add a channel by link.** Paste a public link (`t.me/name`, `@name`), a private link (`t.me/c/…`),
   an invite link (`t.me/+…`) or a numeric ID.
3. **See stats.** Total messages, counts for photos, videos, documents, audio, voice and GIFs, latest post,
   member count.
4. **Browse with buttons.** Page through messages newest first, 10 or 20 per page, filtered by type.
5. **Download with a preview.** Choose *Newest* or *Oldest* 10/20/50, or a custom number. You see the message
   count and estimated size, then confirm. Progress is shown in one message that updates live. You can cancel.

Each download creates `downloads/<chat_id>/job-<id>/` containing the media files and a `messages.jsonl` with the
text, date, type and file name of every message.

## Safety defaults

- **Owner-only.** Only Telegram user IDs in `OWNER_IDS` get any response. Everyone else is silently ignored.
- **Own channels by default.** A chat is refused unless the logged-in account is its owner or admin.
  Set `ALLOW_NON_ADMIN_CHANNELS=true` only if you want to read chats you merely follow.
- **Encrypted session.** The userbot session is never stored in plain text.
- **Sensitive input is deleted when Telegram allows it.** Bots often cannot delete a user's messages in private
  chats, so the bot asks you to delete the code and password yourself.
- **Rate-limit aware.** Every Telegram call goes through FloodWait handling. Downloads run one at a time with a pause
  between items.
- **Disk check.** A job will not start if free space is below its estimated size plus 200 MB.
- **Size cap.** Files above `MAX_FILE_SIZE_MB` are skipped. Their metadata is still saved.

## Setup

### 1. Get the credentials

| What | Where |
|---|---|
| Bot token (control bot) | Talk to [@BotFather](https://t.me/BotFather), `/newbot` |
| `API_ID`, `API_HASH` | Log in at [my.telegram.org](https://my.telegram.org) → *API development tools* |
| Your numeric user ID | Message [@userinfobot](https://t.me/userinfobot) |

### 2. Configure

```bash
cp .env.example .env
# edit .env: BOT_TOKEN, API_ID, API_HASH, OWNER_IDS
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
# paste the output as SESSION_ENCRYPTION_KEY in .env
```

Keep `SESSION_ENCRYPTION_KEY` safe. If you lose it, the saved login cannot be read and you have to `/login` again.

### 3. Run locally

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python -m tgvault
```

### 4. Or run with Docker

```bash
docker build -t tgvault .
docker run -d --name tgvault --env-file .env \
  -v "$PWD/data:/app/data" -v "$PWD/downloads:/app/downloads" tgvault
```

## Usage

| Command / action | Result |
|---|---|
| `/start` or `/menu` | Main menu |
| `/login` | Start the userbot login (phone → code → optional 2FA) |
| `/logout` | Revoke the userbot session on Telegram and forget it locally |
| *paste a channel link* | Verify access, save the channel, show its stats |
| `/channels` | Your saved channels |
| `/jobs` | Recent download jobs |
| `/status` | Userbot state and queue length |
| `/cancel` | Abort the current prompt |

The userbot account must be a member of the chat. For private channels, join them with that account first or paste
the invite link.

## Project layout

```
tgvault/
  __main__.py   entry point: wiring, startup, shutdown
  config.py     settings and validation from environment variables
  bot.py        owner-only handlers, login conversation, button routing
  userbot.py    userbot login (phone/OTP/2FA), session persistence, logout
  channels.py   link resolution, admin check, stats, message windows
  media.py      media kind, size, preview formatting
  jobs.py       download queue, progress, cancel, disk check, metadata export
  ui.py         keyboards, callback encoding (≤64 bytes), HTML text
  db.py         SQLite: account, chats, jobs
  crypto.py     Fernet wrapper for the session string
  utils.py      link parser, sizes, filenames, FloodWait retry
tests/          unit tests, including fakes for the Telegram client
```

## Tests

```bash
pip install -r requirements-dev.txt
pytest
```

The suite covers config validation, link parsing, encryption, the database, keyboard callback limits and routing,
selection math (newest/oldest), and the download job (media, metadata, oversized files, cancel, disk check).

## Limitations and honest notes

- The Telegram-facing code is tested against **fakes**, not a live account. Run it once with a test channel before
  relying on it. Pyrogram is pinned to `2.0.106`.
- Only **one** userbot account is supported, and downloads run **one at a time**.
- Job state is in memory while a job runs. A restart marks running jobs as failed.
- Downloads are stored unencrypted on disk. Protect the `downloads/` folder accordingly.
- Use this on channels you own or have rights to. Automating a user account can get it limited by Telegram.
  Respect Telegram's Terms of Service and copyright.
