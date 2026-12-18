# Telegram Bot Hosting

A lightweight, self-hosted system for running **multiple Telegram bots** on one machine and managing them from Telegram itself.

It has two parts:

- **Runner (`app.py`)**: a supervisor that launches every enabled bot as its own subprocess, writes per-bot logs, and auto-restarts crashed bots. After 5 consecutive crashes a bot is disabled to protect the CPU.
- **Manager Bot (`bots/manager_bot`)**: a Telegram bot you chat with to add, start, stop, restart, delete and back up bots, view logs, browse and edit files, and run terminal commands.

## Features

- Add a new bot by sending a `.zip` (must contain an `app.py`; `requirements.txt` is installed automatically)
- Start / Stop / Restart / Delete bots from Telegram
- Live log viewer, file browser and in-chat file editor
- Backup and import of bot data
- Owner plus authorized-admin access control
- Terminal access (owner only by default)

## Project structure

```
.
├── app.py                  # Runner / supervisor
├── requirements.txt        # Python dependencies
├── .env.example            # Template for your secrets
├── .gitignore
└── bots/
    └── manager_bot/
        ├── app.py          # Manager bot (Telegram interface)
        └── config.py       # Reads settings from .env
```

Files such as `bots.json`, `logs/` and `database.json` are created automatically on first run.

## Requirements

- Python 3.9 or newer
- A Telegram bot token from [@BotFather](https://t.me/BotFather)
- Your numeric Telegram user ID from [@userinfobot](https://t.me/userinfobot)

## Setup

1. **Clone the repo**

   ```bash
   git clone https://github.com/<your-username>/<your-repo>.git
   cd <your-repo>
   ```

2. **Install dependencies**

   ```bash
   pip install -r requirements.txt
   ```

3. **Create your `.env` file**

   ```bash
   cp .env.example .env
   ```

   Open `.env` and fill in your values:

   ```env
   BOT_TOKEN=123456789:your_token_from_botfather
   ADMIN_ID=123456789
   ```

4. **Run it**

   ```bash
   python app.py
   ```

5. Open your bot in Telegram and send `/start`.

To keep it running 24/7, use a VPS with `screen`, `tmux`, or a `systemd` service.

## Adding your own bots

1. In the manager bot, tap **➕ Add Bot** and enter a name.
2. Send a `.zip` containing your bot. It must have an `app.py` at its root. Include a `requirements.txt` if it needs packages.
3. Start it from the bot list.

## Security notes

- **Never commit `.env`.** It is listed in `.gitignore`. If a token ever leaks, revoke it in @BotFather (`/revoke`) and update `.env`.
- The **Terminal** feature gives full shell access to the host. It is restricted to `ADMIN_ID` by default (`TERMINAL_OWNER_ONLY = True` in `bots/manager_bot/app.py`). Keep it that way.
- Only add authorized users you fully trust. They can run code on your server by uploading bots.
- Uploaded bots run with the same permissions as the runner. Only upload code you trust.

## License

Add a license of your choice (for example MIT) before making the repository public.
