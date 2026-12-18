import os

# ==========================================
# PATH CONFIGURATIONS
# ==========================================
MANAGER_DIR = os.path.dirname(os.path.abspath(__file__))
BASE_DIR = os.path.dirname(os.path.dirname(MANAGER_DIR))

BOTS_DIR = os.path.join(BASE_DIR, "bots")
BOTS_JSON = os.path.join(BASE_DIR, "bots.json")
COMMANDS_JSON = os.path.join(BASE_DIR, "commands.json")
LOGS_DIR = os.path.join(BASE_DIR, "logs")
DB_JSON = os.path.join(MANAGER_DIR, "database.json")


# ==========================================
# LOAD SECRETS FROM .env (no extra packages needed)
# ==========================================
def _load_env_file(path: str) -> None:
    """Reads KEY=VALUE lines from a .env file into os.environ.
    Variables that are already set in the real environment win."""
    if not os.path.isfile(path):
        return
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            os.environ.setdefault(key, value)


_load_env_file(os.path.join(BASE_DIR, ".env"))


# ==========================================
# SECURITY & AUTHENTICATION
# ==========================================
# Telegram Bot Token from @BotFather  ->  set BOT_TOKEN in .env
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()

# Primary Owner ID (full control, incl. user access management)  ->  set ADMIN_ID in .env
# Get your numeric ID from @userinfobot on Telegram.
try:
    ADMIN_ID = int(os.getenv("ADMIN_ID", "0").strip())
except ValueError:
    ADMIN_ID = 0
