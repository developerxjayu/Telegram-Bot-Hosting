import json
import os
import shutil
import zipfile
import time
import logging
import re
import asyncio
import codecs
import difflib
import hashlib
import html
import io
import signal
import sqlite3
import sys
import tempfile
from datetime import datetime
from pathlib import Path

from telegram import (
    Update,
    ReplyKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardRemove,
)
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    ConversationHandler,
    ContextTypes,
    filters,
)

from telegram.error import BadRequest, RetryAfter

import config

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s", level=logging.INFO
)
logger = logging.getLogger(__name__)
logging.getLogger("httpx").setLevel(logging.WARNING)

# Conversation States
WAITING_BOT_NAME = 1
WAITING_ZIP = 2
WAITING_ADD_USER = 3
WAITING_REMOVE_USER = 4

# --- Settings for the new features ---
TERMINAL_OWNER_ONLY = True        # True: only config.ADMIN_ID may use the Terminal (it is a full shell!)
TERMINAL_TIMEOUT = 600            # default seconds before a command is killed (override: timeout <n> <cmd>)
MAX_TIMEOUT = 86400               # upper limit for a custom timeout
CONSOLE_LINES = 25                # lines shown in the console message
CONSOLE_MAX_CHARS = 3500          # safely below Telegram's 4096 limit
LIVE_UPDATE_INTERVAL = 1.0        # seconds between live console edits while a command runs
HISTORY_MAX_LINES = 500           # saved terminal history size
MAX_CAPTURE_CHARS = 5_000_000     # max output kept in memory per command
FILES_PAGE_SIZE = 30              # entries per page in the file browser
EDIT_CHUNK = 10                   # lines per screen in the in-chat editor
EDIT_BUDGET = 3200                # max characters of file text per editor message
EDIT_MAX_BYTES = 1_000_000        # larger files can't be edited in chat
TERMINAL_HISTORY_FILE = os.path.join(config.MANAGER_DIR, "terminal_history.json")
SKIP_DIRS = {"__pycache__", ".git", "node_modules", "venv", ".venv"}   # ignored when searching for .db files

# --- Button labels (one place, so keyboards and handlers always match) ---
BTN_START = "▶️ Start "
BTN_STOP = "⏹ Stop "
BTN_CRASHED = "⚠️ Crashed "
BTN_RESTART = "🔄 Restart "
BTN_LOGS = "📜 View Logs "
BTN_DELETE = "🗑 Delete "
BTN_BACKUP = "💾 Backup "
BTN_FILES = "🗂 Files "
BTN_TERMINAL = "🖥 Terminal"
BTN_MAIN_BACK = "🔙 Back"
BTN_BACK = "⬅️ Back"
BTN_IMPORT = "📥 Import Backup"
BTN_DOWNLOAD = "📤 Download Backup"
BTN_FILE_CHANGE = "🔁 Change File"
BTN_FILE_DOWNLOAD = "📥 Download File"
BTN_FILE_DELETE = "🗑 Delete File"
BTN_YES_DELETE_BOT = "✅ Yes, Delete Bot "
BTN_YES_DELETE_FILE = "✅ Yes, Delete File"
BTN_CANCEL = "❌ Cancel"
BTN_FILE_EDIT = "✏️ Edit File"
BTN_EDIT_PREV = "⬆️ Previous 10"
BTN_EDIT_NEXT = "⬇️ Next 10"
BTN_EDIT_LINES = "✏️ Edit these lines"
BTN_EDIT_REMOVE = "❌ Remove these lines"
BTN_EDIT_GOTO = "🔢 Go to line"
BTN_EDIT_UNDO = "↩️ Undo last save"
BTN_EDIT_SAVE = "💾 Save"
BTN_EDIT_FIX = "↹ Restore edges"
BTN_PREV = "◀️ Prev"
BTN_NEXT = "Next ▶️"
ACTION_PREFIXES = (BTN_START, BTN_STOP, BTN_CRASHED, BTN_RESTART, BTN_LOGS, BTN_DELETE)

def load_db() -> dict:
    """Loads database.json file."""
    if not os.path.exists(config.DB_JSON):
        db = {
            "owner_id": config.ADMIN_ID,
            "authorized_users": [config.ADMIN_ID],
            "manager_version": "2.0.0"
        }
        save_db(db)
        return db
    try:
        with open(config.DB_JSON, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        logger.error(f"Error loading database.json: {e}")
        return {"owner_id": config.ADMIN_ID, "authorized_users": [config.ADMIN_ID]}

def save_db(data: dict):
    """Saves updated data to database.json."""
    with open(config.DB_JSON, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4)

def is_authorized(user_id: int) -> bool:
    """Checks if user ID is in authorized_users list."""
    db = load_db()
    return user_id in db.get("authorized_users", []) or user_id == config.ADMIN_ID

def read_bots_json() -> dict:
    """Reads bots registry JSON."""
    if not os.path.exists(config.BOTS_JSON):
        return {"bots": []}
    try:
        with open(config.BOTS_JSON, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        logger.error(f"Error reading bots.json: {e}")
        return {"bots": []}

def write_bots_json(data: dict):
    """Writes updated bot list to bots.json."""
    with open(config.BOTS_JSON, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4)

def send_runner_command(action: str, bot_name: str):
    """Sends IPC commands to app.py runner."""
    command = {"action": action, "bot": bot_name}
    with open(config.COMMANDS_JSON, "w", encoding="utf-8") as f:
        json.dump(command, f, indent=4)

def get_main_keyboard() -> ReplyKeyboardMarkup:
    """Main Home Menu Keyboard."""
    keyboard = [
        [KeyboardButton("👤 Profile"), KeyboardButton("🤖 Manage Bots")],
        [KeyboardButton("📡 Ping"), KeyboardButton("👥 User Config")],
        [KeyboardButton(BTN_TERMINAL)]
    ]
    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True)

def get_manage_keyboard() -> ReplyKeyboardMarkup:
    """Bot Management Keyboard."""
    keyboard = [
        [KeyboardButton("➕ Add Bot"), KeyboardButton("📂 My Bots")],
        [KeyboardButton("🔙 Main Menu")]
    ]
    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True)

def get_user_config_keyboard() -> ReplyKeyboardMarkup:
    """User Configuration Keyboard."""
    keyboard = [
        [KeyboardButton("➕ Add User"), KeyboardButton("➖ Remove User")],
        [KeyboardButton("📋 User List"), KeyboardButton("🔙 Main Menu")]
    ]
    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True)

def get_bots_list_keyboard() -> ReplyKeyboardMarkup:
    """Lists installed bots as reply keyboard buttons."""
    data = read_bots_json()
    keyboard = []
    installed_bots = [b["name"] for b in data.get("bots", []) if b["name"] != "manager_bot"]

    for name in installed_bots:
        keyboard.append([KeyboardButton(f"🤖 {name}")])

    keyboard.append([KeyboardButton("🔙 Bot Menu")])
    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True)

def get_bot_control_keyboard(bot_name: str) -> ReplyKeyboardMarkup:
    """Reply Keyboard controls for individual bots."""
    data = read_bots_json()
    entry = next((b for b in data.get("bots", []) if b["name"] == bot_name), None)

    # One toggle button showing the bot's current action: Start / Stop / Crashed
    if entry and entry.get("crashed", False):
        toggle = f"{BTN_CRASHED}{bot_name}"
    elif entry and entry.get("enabled", False):
        toggle = f"{BTN_STOP}{bot_name}"
    else:
        toggle = f"{BTN_START}{bot_name}"

    keyboard = [
        [KeyboardButton(toggle), KeyboardButton(f"{BTN_RESTART}{bot_name}")],
        [KeyboardButton(f"{BTN_LOGS}{bot_name}"), KeyboardButton(f"{BTN_BACKUP}{bot_name}")],
        [KeyboardButton(f"{BTN_FILES}{bot_name}"), KeyboardButton(f"{BTN_DELETE}{bot_name}")],
        [KeyboardButton("🔙 Bot List")]
    ]
    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True)

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Start command handler."""
    user = update.effective_user
    context.user_data["mode"] = None
    set_term_open(user.id, False)
    if not is_authorized(user.id):
        await update.message.reply_text("⛔ **Access Denied:** You are not an authorized user.")
        return

    await update.message.reply_text(
        f"👋 **Welcome {user.first_name}!**\nSelect an option from the menu below:",
        reply_markup=get_main_keyboard(),
        parse_mode="Markdown"
    )

async def handle_main_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Main keyboard routing engine."""
    user = update.effective_user
    if not is_authorized(user.id):
        return

    text = update.message.text.strip()

    # New features (terminal, backup, files, delete confirmation) are routed first
    if await route_new_features(update, context, text):
        return

    # --- Profile Button ---
    if text == "👤 Profile":
        data = read_bots_json()
        total_bots = len([b for b in data.get("bots", []) if b["name"] != "manager_bot"])
        db = load_db()

        msg = (
            "👤 **User Profile Info**\n\n"
            f"🆔 **User ID:** `{user.id}`\n"
            f"👤 **Username:** @{user.username or 'N/A'}\n"
            f"🔑 **Role:** {'👑 Owner' if user.id == config.ADMIN_ID else '🛡️ Authorized Admin'}\n"
            f"🤖 **Active Managed Bots:** `{total_bots}`\n"
            f"👥 **Total Authorized Users:** `{len(db.get('authorized_users', []))}`"
        )
        await update.message.reply_text(msg, parse_mode="Markdown", reply_markup=get_main_keyboard())

    # --- Manage Bots Submenu ---
    elif text == "🤖 Manage Bots":
        await update.message.reply_text(
            "⚙️ **Bot Management**\nChoose an action:",
            reply_markup=get_manage_keyboard(),
            parse_mode="Markdown"
        )

    # --- Ping Button ---
    elif text == "📡 Ping":
        await handle_ping(update, context)

    # --- User Config Submenu ---
    elif text == "👥 User Config":
        await update.message.reply_text(
            "👥 **User Configuration Panel**\nAdd or manage authorized bot administrators:",
            reply_markup=get_user_config_keyboard(),
            parse_mode="Markdown"
        )

    # --- Back to Main Menu ---
    elif text in ["🔙 Main Menu", "🔙 Back"]:
        await update.message.reply_text("🔙 Returning to Main Menu:", reply_markup=get_main_keyboard())

    # --- Back to Bot Submenu ---
    elif text == "🔙 Bot Menu":
        await update.message.reply_text("⚙️ Bot Management", reply_markup=get_manage_keyboard())

    # --- My Bots / Bot List Submenu ---
    elif text in ["📂 My Bots", "🔙 Bot List"]:
        await display_bots_list(update, context)

    # --- Open Specific Bot Dashboard ---
    elif text.startswith("🤖 "):
        bot_name = text.replace("🤖 ", "").strip()
        await show_bot_dashboard(update, context, bot_name)

    # --- Bot Action Triggers via Keyboard ---
    elif text.startswith(ACTION_PREFIXES):
        await handle_bot_action(update, context, text)

    # --- User Config Menu Actions ---
    elif text == "📋 User List":
        await display_user_list(update, context)

async def handle_ping(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Calculates server latency and reports bot process status."""
    start_time = time.time()
    msg = await update.message.reply_text("📡 *Pinging server and checking bot states...*", parse_mode="Markdown")
    latency = round((time.time() - start_time) * 1000, 2)

    data = read_bots_json()
    bots_list = [b for b in data.get("bots", []) if b["name"] != "manager_bot"]

    status_text = f"⚡ **Manager Latency:** `{latency} ms`\n\n📊 **Bot Status Summary:**\n"

    if not bots_list:
        status_text += "_No secondary bots registered._"
    else:
        for b in bots_list:
            b_name = b["name"]
            if b.get("crashed", False):
                st = "⚠️ Crashed (Auto-Stopped)"
            elif b.get("enabled", False):
                st = "🟢 Running"
            else:
                st = "🔴 Stopped"
            status_text += f"• `{b_name}`: {st}\n"

    await msg.edit_text(status_text, parse_mode="Markdown")

async def display_bots_list(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Displays installed bots keyboard."""
    data = read_bots_json()
    installed_bots = [b for b in data.get("bots", []) if b["name"] != "manager_bot"]

    if not installed_bots:
        await update.message.reply_text(
            "❌ No bots installed yet. Click **➕ Add Bot** to upload one.",
            reply_markup=get_manage_keyboard(),
            parse_mode="Markdown"
        )
        return

    await update.message.reply_text(
        "📂 **Select a Bot from the list below:**",
        reply_markup=get_bots_list_keyboard(),
        parse_mode="Markdown"
    )

async def show_bot_dashboard(update: Update, context: ContextTypes.DEFAULT_TYPE, bot_name: str):
    """Shows dashboard keyboard for selected bot."""
    data = read_bots_json()
    bot_entry = next((b for b in data.get("bots", []) if b["name"] == bot_name), None)

    if not bot_entry:
        await update.message.reply_text("❌ Bot not found.", reply_markup=get_bots_list_keyboard())
        return

    context.user_data["bot"] = bot_name
    context.user_data["view"] = "dashboard"
    context.user_data["mode"] = None

    if bot_entry.get("crashed", False):
        status = "⚠️ **Crashed / Max Failure Limit Reached**"
    elif bot_entry.get("enabled", False):
        status = "🟢 **Running**"
    else:
        status = "🔴 **Stopped**"

    msg = (
        f"🤖 **Bot:** `{bot_name}`\n"
        f"**Status:** {status}\n\n"
        "Select a control action below:"
    )

    await update.message.reply_text(
        msg,
        parse_mode="Markdown",
        reply_markup=get_bot_control_keyboard(bot_name)
    )

async def handle_bot_action(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str):
    """Processes Start/Stop/Crashed (single toggle), Restart, View Logs, and Delete (with confirmation)."""
    data = read_bots_json()
    bots_list = data.get("bots", [])
    ud = context.user_data

    toggle_prefix = next((p for p in (BTN_START, BTN_STOP, BTN_CRASHED) if text.startswith(p)), None)

    if toggle_prefix in (BTN_START, BTN_CRASHED):
        bot_name = text[len(toggle_prefix):].strip()
        ud["bot"], ud["view"] = bot_name, "dashboard"
        send_runner_command("start", bot_name)

        bot_entry = next((b for b in bots_list if b["name"] == bot_name), None)
        if bot_entry:
            bot_entry["enabled"] = True
            bot_entry["crashed"] = False
            write_bots_json(data)

        await update.message.reply_text(
            f"🚀 **Command dispatched:** Starting `{bot_name}`...",
            parse_mode="Markdown",
            reply_markup=get_bot_control_keyboard(bot_name)
        )

    elif toggle_prefix == BTN_STOP:
        bot_name = text[len(BTN_STOP):].strip()
        ud["bot"], ud["view"] = bot_name, "dashboard"
        send_runner_command("stop", bot_name)

        bot_entry = next((b for b in bots_list if b["name"] == bot_name), None)
        if bot_entry:
            bot_entry["enabled"] = False
            bot_entry["crashed"] = False
            write_bots_json(data)

        await update.message.reply_text(
            f"⏹ **Command dispatched:** Stopping `{bot_name}`...",
            parse_mode="Markdown",
            reply_markup=get_bot_control_keyboard(bot_name)
        )

    elif text.startswith(BTN_RESTART):
        bot_name = text[len(BTN_RESTART):].strip()
        ud["bot"], ud["view"] = bot_name, "dashboard"
        send_runner_command("restart", bot_name)

        bot_entry = next((b for b in bots_list if b["name"] == bot_name), None)
        if bot_entry:
            bot_entry["enabled"] = True
            bot_entry["crashed"] = False
            write_bots_json(data)

        await update.message.reply_text(
            f"🔄 **Command dispatched:** Restarting `{bot_name}`...",
            parse_mode="Markdown",
            reply_markup=get_bot_control_keyboard(bot_name)
        )

    elif text.startswith(BTN_LOGS):
        bot_name = text[len(BTN_LOGS):].strip()
        log_path = os.path.join(config.LOGS_DIR, f"{bot_name}.log")

        if not os.path.exists(log_path):
            await update.message.reply_text(f"ℹ️ No logs recorded for `{bot_name}` yet.", parse_mode="Markdown")
            return

        with open(log_path, "r", encoding="utf-8", errors="ignore") as f:
            lines = f.readlines()

        if not lines:
            await update.message.reply_text(f"📜 Log file for `{bot_name}` is empty.", parse_mode="Markdown")
            return

        # Fetch last 200 lines
        last_200 = lines[-200:]
        log_text = "".join(last_200)

        # Telegram text limit check (safety cap around 3800 chars for code block formatting)
        if len(log_text) > 3800:
            log_text = "..." + log_text[-3800:]

        await update.message.reply_text(
            f"📜 **Last 200 Lines Log for `{bot_name}`:**\n```\n{log_text}\n```",
            parse_mode="Markdown"
        )

    elif text.startswith(BTN_DELETE):
        # Never delete immediately: ask for confirmation first
        bot_name = text[len(BTN_DELETE):].strip()
        if not bot_registered(bot_name):
            await update.message.reply_text("❌ Bot not found.", reply_markup=get_bots_list_keyboard())
            return
        ud["bot"], ud["view"] = bot_name, "bot_del_confirm"
        await update.message.reply_text(
            f"⚠️ <b>Delete bot <code>{esc(bot_name)}</code>?</b>\n"
            "Its folder, files and databases will be permanently removed.",
            parse_mode="HTML",
            reply_markup=keyboard_from_rows([[f"{BTN_YES_DELETE_BOT}{bot_name}", BTN_CANCEL]])
        )

async def display_user_list(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Lists all authorized user IDs."""
    db = load_db()
    users = db.get("authorized_users", [])
    owner = db.get("owner_id", config.ADMIN_ID)

    msg = "📋 **Authorized Administrator Users:**\n\n"
    for uid in users:
        role = "👑 Owner" if uid == owner else "🛡️ Admin"
        msg += f"• `{uid}` ({role})\n"

    await update.message.reply_text(msg, parse_mode="Markdown")

async def add_user_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Starts conversation to add new authorized user."""
    user = update.effective_user
    if not is_authorized(user.id):
        return ConversationHandler.END

    await update.message.reply_text(
        "➕ **Send the numeric Telegram User ID to authorize:**\n\n"
        "_(Send /cancel to abandon)_",
        parse_mode="Markdown",
        reply_markup=ReplyKeyboardRemove()
    )
    return WAITING_ADD_USER

async def process_add_user(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Processes newly added Telegram User ID."""
    text = update.message.text.strip()
    if not text.isdigit():
        await update.message.reply_text("❌ Invalid ID. Please send numbers only:")
        return WAITING_ADD_USER

    new_id = int(text)
    db = load_db()

    if new_id in db["authorized_users"]:
        await update.message.reply_text("ℹ️ User is already authorized.", reply_markup=get_user_config_keyboard())
        return ConversationHandler.END

    db["authorized_users"].append(new_id)
    save_db(db)

    await update.message.reply_text(
        f"✅ **User `{new_id}` added to authorized users!**",
        parse_mode="Markdown",
        reply_markup=get_user_config_keyboard()
    )
    return ConversationHandler.END

async def remove_user_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Starts conversation to remove an authorized user."""
    user = update.effective_user
    if user.id != config.ADMIN_ID:
        await update.message.reply_text("⛔ Only Primary Owner can remove users.")
        return ConversationHandler.END

    await update.message.reply_text(
        "➖ **Send the Telegram User ID to remove:**\n\n"
        "_(Send /cancel to abandon)_",
        parse_mode="Markdown",
        reply_markup=ReplyKeyboardRemove()
    )
    return WAITING_REMOVE_USER

async def process_remove_user(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Removes user ID from authorized list."""
    text = update.message.text.strip()
    if not text.isdigit():
        await update.message.reply_text("❌ Invalid ID. Please send numbers only:")
        return WAITING_REMOVE_USER

    target_id = int(text)
    if target_id == config.ADMIN_ID:
        await update.message.reply_text("❌ Cannot remove Primary Owner ID.", reply_markup=get_user_config_keyboard())
        return ConversationHandler.END

    db = load_db()
    if target_id not in db["authorized_users"]:
        await update.message.reply_text("ℹ️ User ID not found in database.", reply_markup=get_user_config_keyboard())
        return ConversationHandler.END

    db["authorized_users"].remove(target_id)
    save_db(db)

    await update.message.reply_text(
        f"🗑 **User `{target_id}` removed successfully.**",
        parse_mode="Markdown",
        reply_markup=get_user_config_keyboard()
    )
    return ConversationHandler.END

async def cancel_config(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Cancels conversation input."""
    context.user_data.clear()
    await update.message.reply_text("Operation cancelled.", reply_markup=get_main_keyboard())
    return ConversationHandler.END

async def add_bot_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Step 1: Ask for Bot Name."""
    if not is_authorized(update.effective_user.id):
        return ConversationHandler.END

    await update.message.reply_text(
        "🤖 **Step 1: Enter a name for your new bot:**\n\n"
        "_(e.g., Support Bot, Music Bot, Main Bot)_\n"
        "_(Send /cancel to abandon)_",
        parse_mode="Markdown",
        reply_markup=ReplyKeyboardRemove()
    )
    return WAITING_BOT_NAME

async def process_bot_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Step 2: Save Bot Name & Prompt for ZIP file."""
    raw_name = update.message.text.strip()
    
    # Strip illegal filesystem path characters while preserving casing and spaces
    bot_name = re.sub(r'[^\w\s-]', '', raw_name).strip()

    if not bot_name or bot_name.lower() == "manager_bot":
        await update.message.reply_text("❌ Invalid bot name or reserved name. Please enter another name:")
        return WAITING_BOT_NAME

    context.user_data["new_bot_name"] = bot_name

    await update.message.reply_text(
        f"📦 **Step 2: Send the ZIP file for `{bot_name}`**\n\n"
        "Requirements:\n"
        "- Must contain `app.py`\n"
        "- Optionally contains `requirements.txt`",
        parse_mode="Markdown"
    )
    return WAITING_ZIP

async def process_zip_file(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Step 3: Extract ZIP file and register bot."""
    doc = update.message.document
    if not doc or not doc.file_name.endswith(".zip"):
        await update.message.reply_text("❌ Please send a valid `.zip` file.")
        return WAITING_ZIP

    bot_name = context.user_data.get("new_bot_name")
    if not bot_name:
        bot_name = Path(doc.file_name).stem.strip()

    target_dir = os.path.join(config.BOTS_DIR, bot_name)
    temp_zip = os.path.join(config.BASE_DIR, f"temp_{doc.file_name}")

    status_msg = await update.message.reply_text("⏳ Downloading and extracting package...")

    try:
        file = await context.bot.get_file(doc.file_id)
        await file.download_to_drive(temp_zip)

        os.makedirs(target_dir, exist_ok=True)

        with zipfile.ZipFile(temp_zip, 'r') as zip_ref:
            zip_ref.extractall(target_dir)

        if os.path.exists(temp_zip):
            os.remove(temp_zip)

        if not os.path.exists(os.path.join(target_dir, "app.py")):
            shutil.rmtree(target_dir)
            await status_msg.edit_text("❌ Extraction failed: `app.py` missing inside ZIP.", parse_mode="Markdown")
            context.user_data.clear()
            return ConversationHandler.END

        req_file = os.path.join(target_dir, "requirements.txt")
        if os.path.exists(req_file):
            await status_msg.edit_text("📦 Installing dependencies from `requirements.txt`...")
            os.system(f"pip install -r {req_file}")

        data = read_bots_json()
        bots_list = data.get("bots", [])

        existing = next((b for b in bots_list if b["name"] == bot_name), None)
        if existing:
            existing["enabled"] = True
            existing["crashed"] = False
        else:
            bots_list.append({"name": bot_name, "enabled": True, "crashed": False})

        data["bots"] = bots_list
        write_bots_json(data)

        send_runner_command("start", bot_name)

        await update.message.reply_text(
            f"✅ **Bot `{bot_name}` added and started successfully!**",
            parse_mode="Markdown",
            reply_markup=get_manage_keyboard()
        )

    except Exception as e:
        logger.error(f"Error handling zip: {e}")
        await update.message.reply_text(
            f"❌ Error uploading bot: `{str(e)}`",
            parse_mode="Markdown",
            reply_markup=get_manage_keyboard()
        )

    context.user_data.clear()
    return ConversationHandler.END

# ==========================================================================
#  NEW FEATURES: delete confirmation, backup, files browser, terminal
# ==========================================================================

# ---------------------------- generic helpers -----------------------------

def esc(value) -> str:
    """HTML-escape text for parse_mode='HTML' messages."""
    return html.escape(str(value), quote=False)

def keyboard_from_rows(rows) -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [[KeyboardButton(t) for t in row] for row in rows], resize_keyboard=True
    )

def terminal_allowed(user_id: int) -> bool:
    if TERMINAL_OWNER_ONLY:
        return user_id == config.ADMIN_ID
    return is_authorized(user_id)

def bot_registered(bot_name: str) -> bool:
    data = read_bots_json()
    return any(b["name"] == bot_name and b["name"] != "manager_bot" for b in data.get("bots", []))

def get_bot_dir(bot_name: str) -> str:
    return os.path.join(config.BOTS_DIR, bot_name)

def safe_join(root: str, rel: str):
    """Joins rel to root and returns the real path, or None if it escapes root."""
    root_real = os.path.realpath(root)
    path = os.path.realpath(os.path.join(root_real, rel))
    if path == root_real or path.startswith(root_real + os.sep):
        return path
    return None

def human_size(n: int) -> str:
    size = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{int(size)} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024

# ------------------------- bot delete confirmation ------------------------

async def perform_bot_delete(update: Update, context: ContextTypes.DEFAULT_TYPE, bot_name: str):
    """Actually deletes the bot (only reached after the user confirms)."""
    if bot_name == "manager_bot":
        await update.message.reply_text("❌ The manager bot cannot be deleted.")
        return

    data = read_bots_json()
    bots_list = data.get("bots", [])

    send_runner_command("delete", bot_name)

    data["bots"] = [b for b in bots_list if b["name"] != bot_name]
    write_bots_json(data)

    target_dir = os.path.join(config.BOTS_DIR, bot_name)
    if os.path.exists(target_dir):
        shutil.rmtree(target_dir)

    context.user_data["view"] = None
    await update.message.reply_text(
        f"🗑 **Bot `{bot_name}` deleted successfully.**",
        parse_mode="Markdown",
        reply_markup=get_bots_list_keyboard()
    )

# ------------------------------- backup -----------------------------------

def find_db_files(bot_name: str):
    """Returns relative paths of every .db file inside the bot's folder."""
    root = get_bot_dir(bot_name)
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for fn in filenames:
            if fn.lower().endswith(".db"):
                found.append(os.path.relpath(os.path.join(dirpath, fn), root))
    return sorted(found, key=str.lower)

def snapshot_db(src: str):
    """Makes a consistent copy of a db (uses SQLite's backup API, falls back to a plain copy)."""
    tmp_dir = tempfile.mkdtemp(prefix="dbsnap_")
    dst = os.path.join(tmp_dir, os.path.basename(src))
    try:
        s = sqlite3.connect(src, timeout=10)
        d = sqlite3.connect(dst)
        try:
            s.backup(d)
        finally:
            d.close()
            s.close()
    except Exception:
        shutil.copy2(src, dst)
    return tmp_dir, dst

async def show_backup_menu(update: Update, context: ContextTypes.DEFAULT_TYPE, intro: str = None,
                           offer_restart: bool = False):
    ud = context.user_data
    bot_name = ud.get("bot")
    if not bot_name or not bot_registered(bot_name):
        await display_bots_list(update, context)
        return

    ud["view"] = "backup"
    ud["mode"] = None
    dbs = await asyncio.to_thread(find_db_files, bot_name)
    text = (intro + "\n\n") if intro else ""
    text += f"💾 <b>Backup — {esc(bot_name)}</b>\n🗄 Database files found: <b>{len(dbs)}</b>"
    await update.message.reply_text(
        text,
        parse_mode="HTML",
        reply_markup=keyboard_from_rows(
            [[BTN_IMPORT, BTN_DOWNLOAD]] + ([[f"{BTN_RESTART}{bot_name}"]] if offer_restart else []) + [[BTN_BACK]]
        )
    )

async def show_db_picker(update: Update, context: ContextTypes.DEFAULT_TYPE, dbs, view: str, title: str):
    ud = context.user_data
    ud["view"] = view
    ud["db_list"] = dbs[:90]
    rows = [[f"🗄 {rel}"] for rel in ud["db_list"]]
    rows.append([BTN_BACK])
    await update.message.reply_text(title, parse_mode="HTML", reply_markup=keyboard_from_rows(rows))

async def send_db_backup(update: Update, context: ContextTypes.DEFAULT_TYPE, rel: str):
    bot_name = context.user_data.get("bot")
    src = safe_join(get_bot_dir(bot_name), rel) if bot_name else None
    if not src or not os.path.isfile(src):
        await update.message.reply_text("❌ Database file not found.")
        return

    status = await update.message.reply_text("⏳ Preparing backup...")
    tmp_dir = None
    try:
        tmp_dir, snap = await asyncio.to_thread(snapshot_db, src)
        with open(snap, "rb") as f:
            await update.message.reply_document(
                document=f,
                filename=os.path.basename(src),
                caption=f"💾 {esc(bot_name)} / {esc(rel)}",
                parse_mode="HTML",
            )
        await status.delete()
    except Exception as e:
        logger.error(f"Backup download error: {e}")
        await status.edit_text(f"❌ Could not send backup: {e}")
    finally:
        if tmp_dir:
            shutil.rmtree(tmp_dir, ignore_errors=True)

async def backup_download_click(update: Update, context: ContextTypes.DEFAULT_TYPE):
    bot_name = context.user_data.get("bot")
    if not bot_name or not bot_registered(bot_name):
        await display_bots_list(update, context)
        return
    dbs = await asyncio.to_thread(find_db_files, bot_name)
    if not dbs:
        await update.message.reply_text("ℹ️ This bot has no .db files.")
    elif len(dbs) == 1:
        await send_db_backup(update, context, dbs[0])
    else:
        await show_db_picker(update, context, dbs, "backup_dl_pick",
                             "📤 <b>Select the database to download:</b>")

async def begin_import(update: Update, context: ContextTypes.DEFAULT_TYPE, rel: str):
    ud = context.user_data
    ud["mode"] = "import_wait"
    ud["view"] = "backup_import"
    ud["import_target"] = rel
    await update.message.reply_text(
        f"📥 <b>Send the .db file now.</b>\nIt will be saved as <code>{esc(rel)}</code> "
        "(renamed automatically, replacing the current file).",
        parse_mode="HTML",
        reply_markup=keyboard_from_rows([[BTN_BACK]])
    )

async def backup_import_click(update: Update, context: ContextTypes.DEFAULT_TYPE):
    bot_name = context.user_data.get("bot")
    if not bot_name or not bot_registered(bot_name):
        await display_bots_list(update, context)
        return
    dbs = await asyncio.to_thread(find_db_files, bot_name)
    if not dbs:
        await update.message.reply_text(
            "ℹ️ This bot has no .db file yet, so its database name is unknown. "
            "Start the bot once so it creates its database, then try again."
        )
    elif len(dbs) == 1:
        await begin_import(update, context, dbs[0])
    else:
        await show_db_picker(update, context, dbs, "backup_imp_pick",
                             "📥 <b>Which database do you want to replace?</b>")

async def do_import_backup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    ud = context.user_data
    doc = update.message.document
    bot_name = ud.get("bot")
    rel = ud.get("import_target")

    if not bot_name or not rel or not bot_registered(bot_name):
        ud["mode"] = None
        await update.message.reply_text("❌ Session expired. Open the bot's Backup menu again.")
        return

    if not doc.file_name or not doc.file_name.lower().endswith(".db"):
        await update.message.reply_text("❌ Please upload a .db file.")
        return

    target = safe_join(get_bot_dir(bot_name), rel)
    if target is None:
        await update.message.reply_text("❌ Invalid target path.")
        return

    tmp = target + ".upload.tmp"
    status = await update.message.reply_text("⏳ Downloading backup...")
    try:
        tg_file = await context.bot.get_file(doc.file_id)
        await tg_file.download_to_drive(tmp)
        os.replace(tmp, target)
        # Stale journal files from the old database must not be applied to the new one
        for suffix in ("-wal", "-shm", "-journal"):
            try:
                os.remove(target + suffix)
            except FileNotFoundError:
                pass
    except Exception as e:
        logger.error(f"Backup import error: {e}")
        if os.path.exists(tmp):
            os.remove(tmp)
        await status.edit_text(f"❌ Import failed: {e}")
        return

    await status.delete()
    await show_backup_menu(
        update, context,
        intro=(f"✅ <b>Backup imported</b> as <code>{esc(rel)}</code>.\n"
               "Restart the bot so it loads the new database.")
        , offer_restart=True
    )

# ------------------------------- files ------------------------------------

async def show_files(update: Update, context: ContextTypes.DEFAULT_TYPE, page: int = None):
    ud = context.user_data
    bot_name = ud.get("bot")
    if not bot_name or not bot_registered(bot_name):
        await display_bots_list(update, context)
        return

    root = get_bot_dir(bot_name)
    rel = ud.get("files_dir", "")
    cur = safe_join(root, rel)
    if cur is None or not os.path.isdir(cur):
        rel, cur = "", os.path.realpath(root)
    ud["files_dir"] = rel

    try:
        names = os.listdir(cur)
    except Exception as e:
        await update.message.reply_text(f"❌ Cannot read folder: {e}")
        return

    dirs = sorted([n for n in names if os.path.isdir(os.path.join(cur, n))], key=str.lower)
    files = sorted([n for n in names if not os.path.isdir(os.path.join(cur, n))], key=str.lower)
    entries = [("dir", n) for n in dirs] + [("file", n) for n in files]

    pages = max(1, (len(entries) + FILES_PAGE_SIZE - 1) // FILES_PAGE_SIZE)
    if page is None:
        page = ud.get("files_page", 0)
    page = max(0, min(page, pages - 1))
    ud["files_page"] = page

    fmap, buttons = {}, []
    for kind, name in entries[page * FILES_PAGE_SIZE:(page + 1) * FILES_PAGE_SIZE]:
        label = f"📁 {name}/" if kind == "dir" else f"📄 {name}"
        fmap[label] = (kind, os.path.join(rel, name))
        buttons.append(label)

    rows = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
    nav = []
    if page > 0:
        nav.append(BTN_PREV)
    if page < pages - 1:
        nav.append(BTN_NEXT)
    if nav:
        rows.append(nav)
    rows.append([BTN_BACK])

    ud["files_map"] = fmap
    ud["view"] = "files"
    ud["mode"] = None

    shown_path = "/" + rel.replace(os.sep, "/") if rel else "/"
    text = (
        f"🗂 <b>Files — {esc(bot_name)}</b>\n"
        f"📍 <code>{esc(shown_path)}</code>\n"
        f"📁 {len(dirs)} folder(s) · 📄 {len(files)} file(s)"
        + (f" · page {page + 1}/{pages}" if pages > 1 else "")
        + ("\n\n<i>(empty folder)</i>" if not entries else "")
    )
    await update.message.reply_text(text, parse_mode="HTML", reply_markup=keyboard_from_rows(rows))

async def show_file_actions(update: Update, context: ContextTypes.DEFAULT_TYPE, rel: str, intro: str = None,
                            offer_restart: bool = False):
    ud = context.user_data
    bot_name = ud.get("bot")
    path = safe_join(get_bot_dir(bot_name), rel) if bot_name else None
    if not path or not os.path.isfile(path):
        await update.message.reply_text("❌ File not found.")
        await show_files(update, context)
        return

    ud["view"] = "file"
    ud["mode"] = None
    ud["sel_file"] = rel
    st = os.stat(path)
    text = (intro + "\n\n") if intro else ""
    text += (
        f"📄 <b>{esc(os.path.basename(path))}</b>\n"
        f"📍 <code>{esc('/' + rel.replace(os.sep, '/'))}</code>\n"
        f"📦 {human_size(st.st_size)} · 🕒 {datetime.fromtimestamp(st.st_mtime).strftime('%Y-%m-%d %H:%M')}"
    )
    await update.message.reply_text(
        text,
        parse_mode="HTML",
        reply_markup=keyboard_from_rows(
            [[BTN_FILE_CHANGE, BTN_FILE_DOWNLOAD], [BTN_FILE_EDIT, BTN_FILE_DELETE]]
            + ([[f"{BTN_RESTART}{bot_name}"]] if offer_restart else []) + [[BTN_BACK]]
        )
    )

async def download_selected_file(update: Update, context: ContextTypes.DEFAULT_TYPE):
    ud = context.user_data
    bot_name, rel = ud.get("bot"), ud.get("sel_file")
    path = safe_join(get_bot_dir(bot_name), rel) if bot_name and rel else None
    if not path or not os.path.isfile(path):
        await update.message.reply_text("❌ File not found.")
        return
    if os.path.getsize(path) > 50 * 1024 * 1024:
        await update.message.reply_text("❌ File is larger than Telegram's 50 MB upload limit.")
        return
    try:
        with open(path, "rb") as f:
            await update.message.reply_document(
                document=f,
                filename=os.path.basename(path),
                caption=f"📄 {esc(rel)}",
                parse_mode="HTML",
            )
    except Exception as e:
        await update.message.reply_text(f"❌ Could not send file: {e}")

async def begin_change_file(update: Update, context: ContextTypes.DEFAULT_TYPE):
    ud = context.user_data
    rel = ud.get("sel_file")
    if not rel:
        await show_files(update, context)
        return
    ud["mode"] = "change_wait"
    ud["view"] = "file_change"
    await update.message.reply_text(
        f"🔁 <b>Send the new file.</b>\nIts name must be exactly "
        f"<code>{esc(os.path.basename(rel))}</code> (case-sensitive).",
        parse_mode="HTML",
        reply_markup=keyboard_from_rows([[BTN_BACK]])
    )

async def do_change_file(update: Update, context: ContextTypes.DEFAULT_TYPE):
    ud = context.user_data
    doc = update.message.document
    bot_name, rel = ud.get("bot"), ud.get("sel_file")
    target = safe_join(get_bot_dir(bot_name), rel) if bot_name and rel else None

    if not target or not os.path.isfile(target):
        ud["mode"] = None
        await update.message.reply_text("❌ File no longer exists.")
        await show_files(update, context)
        return

    if doc.file_name != os.path.basename(target):
        await update.message.reply_text("❌️ File name not matched. Please upload the required file.")
        return

    tmp = os.path.join(os.path.dirname(target), f".{os.path.basename(target)}.upload.tmp")
    status = await update.message.reply_text("⏳ Downloading file...")
    try:
        tg_file = await context.bot.get_file(doc.file_id)
        await tg_file.download_to_drive(tmp)
        try:
            shutil.copymode(target, tmp)
        except Exception:
            pass
        os.replace(tmp, target)
    except Exception as e:
        logger.error(f"Change file error: {e}")
        if os.path.exists(tmp):
            os.remove(tmp)
        await status.edit_text(f"❌ Could not change file: {e}")
        return

    await status.delete()
    await show_file_actions(update, context, rel, intro="✅ <b>File replaced.</b> Restart the bot to apply code changes.",
                              offer_restart=True)

async def delete_selected_file(update: Update, context: ContextTypes.DEFAULT_TYPE):
    ud = context.user_data
    bot_name, rel = ud.get("bot"), ud.get("sel_file")
    target = safe_join(get_bot_dir(bot_name), rel) if bot_name and rel else None
    if ud.get("view") != "file_del_confirm" or not target:
        await update.message.reply_text("❌ Session expired. Select the file again.")
        await show_files(update, context)
        return
    try:
        if os.path.isfile(target):
            os.remove(target)
    except Exception as e:
        await update.message.reply_text(f"❌ Could not delete file: {e}")
        return
    ud["sel_file"] = None
    await update.message.reply_text(f"🗑 Deleted <code>{esc(rel)}</code>", parse_mode="HTML")
    await show_files(update, context)

# --------------------------- in-chat line editor --------------------------

def sha1_hex(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()

def load_text_lines(path: str):
    """Reads a text file as a list of lines. Raises ValueError if it is not safely editable."""
    if os.path.getsize(path) > EDIT_MAX_BYTES:
        raise ValueError("File is larger than 1 MB, so it can't be edited in chat.")
    with open(path, "rb") as f:
        data = f.read()
    if b"\x00" in data:
        raise ValueError("This looks like a binary file, so it can't be edited in chat.")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("This file is not UTF-8 text, so it can't be edited in chat.")
    crlf = "\r\n" in text
    text = text.replace("\r\n", "\n")
    trailing = text.endswith("\n")
    lines = text.split("\n")
    if trailing:
        lines.pop()
    if text == "":
        lines = []
    return lines, crlf, trailing, data

def lines_to_bytes(lines, crlf: bool, trailing: bool) -> bytes:
    text = "\n".join(lines)
    if lines and trailing:
        text += "\n"
    if crlf:
        text = text.replace("\n", "\r\n")
    return text.encode("utf-8")

def fit_chunk(lines, start: int):
    """How many lines (max EDIT_CHUNK) fit in one message. Returns (count, single_line_too_long)."""
    used, count = 0, 0
    for i in range(start, min(start + EDIT_CHUNK, len(lines))):
        cost = len(esc(lines[i])) + 12
        if count == 0 and cost > EDIT_BUDGET:
            return 1, True
        if used + cost > EDIT_BUDGET:
            break
        used += cost
        count += 1
    return count, False

def python_syntax_note(rel: str, lines) -> str:
    if not rel.lower().endswith(".py"):
        return ""
    try:
        compile("\n".join(lines) + "\n", rel, "exec")
        return "✅ Python syntax OK"
    except SyntaxError as e:
        return f"⚠️ SyntaxError on line {e.lineno}: {esc(e.msg)}"
    except Exception as e:
        return f"⚠️ {type(e).__name__}: {esc(e)}"

def _indent(line: str) -> str:
    return line[:len(line) - len(line.lstrip(" \t"))]

def edge_fix(old, new):
    """Telegram strips the first line's indentation and blank lines at the start/end of a message.
    Returns (fixed_lines, notes) restoring what the original chunk had."""
    if not old or not new or not any(l.strip() for l in old) or not any(l.strip() for l in new):
        return list(new), []
    fixed, notes = list(new), []

    io = next(i for i, l in enumerate(old) if l.strip())
    inn = next(i for i, l in enumerate(fixed) if l.strip())
    if _indent(old[io]) and not _indent(fixed[inn]):
        fixed[inn] = _indent(old[io]) + fixed[inn]
        notes.append("first-line indentation")

    def blanks(seq, reverse=False):
        n = 0
        for l in (reversed(seq) if reverse else seq):
            if l.strip():
                break
            n += 1
        return n

    lead = blanks(old) - blanks(fixed)
    if lead > 0:
        fixed = [""] * lead + fixed
        notes.append("blank lines at the start")
    trail = blanks(old, True) - blanks(fixed, True)
    if trail > 0:
        fixed = fixed + [""] * trail
        notes.append("blank lines at the end")
    return fixed, notes

def make_diff(old, new, limit: int = 2400) -> str:
    out = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, old, new).get_opcodes():
        if tag == "equal":
            block = old[i1:i2]
            if len(block) <= 3:
                out += ["  " + l for l in block]
            else:
                out += ["  " + block[0], f"  ⋯ ({len(block) - 2} unchanged)", "  " + block[-1]]
        else:
            out += ["- " + l for l in old[i1:i2]]
            out += ["+ " + l for l in new[j1:j2]]
    text = "\n".join(out)
    truncated = False
    while len(esc(text)) > limit and "\n" in text:
        text = text.rsplit("\n", 1)[0]
        truncated = True
    return text + ("\n… (diff truncated)" if truncated else "")

def edit_target(ud: dict):
    bot_name, rel = ud.get("bot"), ud.get("sel_file")
    if not bot_name or not rel or not bot_registered(bot_name):
        return None
    path = safe_join(get_bot_dir(bot_name), rel)
    if not path or not os.path.isfile(path):
        return None
    return rel, path

def editor_rows(bot_name: str):
    """Bottom buttons of the code viewer (constant, so scrolling never needs a new keyboard)."""
    return [
        [BTN_EDIT_PREV, BTN_EDIT_NEXT],
        [BTN_EDIT_LINES, BTN_EDIT_REMOVE],
        [BTN_EDIT_GOTO, BTN_EDIT_UNDO],
        [f"{BTN_RESTART}{bot_name}"],
        [BTN_BACK],
    ]

async def show_edit_view(update: Update, context: ContextTypes.DEFAULT_TYPE, start: int = None,
                         intro: str = None, offer_restart: bool = False, in_place: bool = False):
    ud = context.user_data
    target = edit_target(ud)
    if not target:
        await update.message.reply_text("❌ File not found.")
        await show_files(update, context)
        return
    rel, path = target
    try:
        lines, crlf, trailing, data = await asyncio.to_thread(load_text_lines, path)
    except ValueError as e:
        await update.message.reply_text(f"❌ {e}")
        await show_file_actions(update, context, rel)
        return

    n = len(lines)
    if start is None:
        start = ud.get("edit_start", 0)
    start = max(0, min(start, max(0, n - 1)))
    count, too_long = fit_chunk(lines, start)
    end = start + count
    ud.update({"view": "edit_view", "mode": None, "edit_start": start, "edit_end": end,
               "edit_too_long": too_long, "edit_n": n})
    ud.setdefault("edit_stack", [])

    if n == 0:
        body = "(empty file)"
        head = f"✏️ <b>{esc(os.path.basename(path))}</b> · empty"
    else:
        width = len(str(n))
        rows = []
        for i in range(start, end):
            line = lines[i]
            if too_long and len(esc(line)) > EDIT_BUDGET:
                line = line[:EDIT_BUDGET // 2] + " …(line too long)"
            rows.append(f"{i + 1:>{width}} | {line}")
        body = "\n".join(rows)
        head = f"✏️ <b>{esc(os.path.basename(path))}</b> · lines {start + 1}–{end} of {n}"

    text = (intro + "\n\n" if intro else "") + head
    if too_long:
        text += "\n⚠️ This line is too long to edit in chat. Use Download / Change File instead."
    text += f"\n<pre>{esc(body)}</pre>"

    chat_id = update.effective_chat.id
    if in_place and ud.get("edit_msg"):
        # Next / Previous: change the existing code message, send nothing new
        try:
            await context.bot.edit_message_text(chat_id=chat_id, message_id=ud["edit_msg"],
                                                text=text, parse_mode="HTML")
            return
        except BadRequest as e:
            if "not modified" in str(e).lower():
                return
            logger.warning(f"Editor in-place edit failed, sending a new message: {e}")
        except Exception as e:
            logger.warning(f"Editor in-place edit failed, sending a new message: {e}")

    # Opening / returning to the code view: the small keyboard message goes ABOVE the code message
    await context.bot.send_message(chat_id=chat_id, text="✏️ Code Editor",
                                   reply_markup=keyboard_from_rows(editor_rows(ud.get("bot"))))
    sent = await context.bot.send_message(chat_id=chat_id, text=text, parse_mode="HTML")
    ud["edit_msg"] = sent.message_id

async def begin_edit_file(update: Update, context: ContextTypes.DEFAULT_TYPE):
    ud = context.user_data
    ud["edit_stack"] = []
    ud["edit_msg"] = None
    await show_edit_view(update, context, start=0)

async def edit_start_editing(update: Update, context: ContextTypes.DEFAULT_TYPE):
    ud = context.user_data
    target = edit_target(ud)
    if not target:
        await update.message.reply_text("❌ File not found.")
        return
    if ud.get("edit_too_long"):
        await show_edit_view(update, context, intro="❌ This line is too long to edit in chat. Use Download / Change File.")
        return
    rel, path = target
    try:
        lines, crlf, trailing, data = await asyncio.to_thread(load_text_lines, path)
    except ValueError as e:
        await update.message.reply_text(f"❌ {e}")
        return

    s, e = ud["edit_start"], ud["edit_end"]
    ud["edit_sig"] = sha1_hex(data)
    ud["mode"] = "edit_wait"
    ud["view"] = "edit_wait"

    if e > s:
        text = (
            f"✏️ <b>Editing lines {s + 1}–{e}</b>\n"
            f"Tap the block to copy it, change it, and send it back. "
            f"Whatever you send replaces lines {s + 1}–{e} (any number of lines).\n"
            "<i>Telegram removes the first line's indentation and blank lines at the very start/end "
            "of a message. You'll see a preview before anything is saved.</i>\n\n"
            f"<pre>{esc(chr(10).join(lines[s:e]))}</pre>"
        )
    else:
        text = "✏️ <b>Empty file.</b> Send the lines you want to add; you'll see a preview first."
    await update.message.reply_text(text, parse_mode="HTML", reply_markup=keyboard_from_rows([[BTN_BACK]]))

NBSP_LIKE = "\u00a0\u2007\u202f"   # non-breaking spaces: Python rejects them in code
INVISIBLE = "\u200b\u2060"         # zero-width characters

def normalize_pasted(text: str, old_lines):
    """Telegram often turns normal spaces into non-breaking spaces when text is copied from a message.
    Converts them back, unless the original lines already contained that character on purpose."""
    original = "\n".join(old_lines)
    count = 0
    for ch in NBSP_LIKE:
        if ch in text and ch not in original:
            count += text.count(ch)
            text = text.replace(ch, " ")
    for ch in INVISIBLE:
        if ch in text and ch not in original:
            count += text.count(ch)
            text = text.replace(ch, "")
    return text, count

async def edit_receive_text(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str):
    ud = context.user_data
    target = edit_target(ud)
    if not target:
        ud["mode"] = None
        await update.message.reply_text("❌ File not found.")
        await show_files(update, context)
        return
    try:
        lines, _, _, _ = await asyncio.to_thread(load_text_lines, target[1])
    except ValueError as e:
        await update.message.reply_text(f"❌ {e}")
        return
    old = lines[ud["edit_start"]:ud["edit_end"]]
    text, fixed_count = normalize_pasted(text, old)
    ud["edit_norm"] = fixed_count
    new_lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    await show_edit_preview(update, context, new_lines)

async def show_edit_preview(update: Update, context: ContextTypes.DEFAULT_TYPE, new_lines):
    ud = context.user_data
    target = edit_target(ud)
    if not target:
        await update.message.reply_text("❌ File not found.")
        return
    rel, path = target
    try:
        lines, crlf, trailing, data = await asyncio.to_thread(load_text_lines, path)
    except ValueError as e:
        await update.message.reply_text(f"❌ {e}")
        return

    if sha1_hex(data) != ud.get("edit_sig"):
        ud["mode"] = None
        await show_edit_view(update, context, intro="⚠️ The file changed on disk while you were editing. Nothing was saved.")
        return

    s, e = ud["edit_start"], ud["edit_end"]
    old = lines[s:e]
    if new_lines == old:
        ud["mode"] = None
        await show_edit_view(update, context, intro="ℹ️ No changes — nothing to save.")
        return

    new_all = lines[:s] + new_lines + lines[e:]
    syntax = python_syntax_note(rel, new_all)
    _, notes = edge_fix(old, new_lines)

    ud["edit_pending"] = {"new": new_lines, "sig": ud["edit_sig"]}
    ud["view"] = "edit_confirm"
    ud["mode"] = None

    if new_lines:
        what = f"{len(old)} line(s) → {len(new_lines)} line(s)"
    else:
        what = f"removing {len(old)} line(s)"
    text = (
        f"👀 <b>Preview — lines {s + 1}–{e}</b>\n"
        f"{what} · file {len(lines)} → {len(new_all)} lines\n"
    )
    if syntax:
        text += syntax + "\n"
    if ud.get("edit_norm"):
        text += (f"ℹ️ Replaced {ud['edit_norm']} non-breaking/invisible character(s) with normal spaces "
                 "(Telegram adds them when text is copied).\n")
    if notes:
        text += f"ℹ️ Telegram may have removed: {', '.join(notes)}. Tap ↹ Restore edges to put them back.\n"
    text += f"<pre>{esc(make_diff(old, new_lines))}</pre>"

    rows = [[BTN_EDIT_SAVE, BTN_CANCEL]]
    if notes:
        rows.append([BTN_EDIT_FIX])
    await update.message.reply_text(text, parse_mode="HTML", reply_markup=keyboard_from_rows(rows))

async def edit_save(update: Update, context: ContextTypes.DEFAULT_TYPE):
    ud = context.user_data
    pend = ud.get("edit_pending")
    target = edit_target(ud)
    if ud.get("view") != "edit_confirm" or not pend or not target:
        await update.message.reply_text("❌ Session expired. Open the editor again.")
        return
    rel, path = target
    try:
        lines, crlf, trailing, data = await asyncio.to_thread(load_text_lines, path)
    except ValueError as e:
        await update.message.reply_text(f"❌ {e}")
        return
    if sha1_hex(data) != pend["sig"]:
        await show_edit_view(update, context, intro="⚠️ The file changed on disk. Nothing was saved.")
        return

    s, e = ud["edit_start"], ud["edit_end"]
    new_all = lines[:s] + pend["new"] + lines[e:]
    out = lines_to_bytes(new_all, crlf, trailing or not lines)
    tmp = path + ".edit.tmp"
    try:
        shutil.copy2(path, path + ".bak")            # one-level backup for Undo
        with open(tmp, "wb") as f:
            f.write(out)
        try:
            shutil.copymode(path, tmp)
        except Exception:
            pass
        os.replace(tmp, path)
    except Exception as ex:
        logger.error(f"Editor save error: {ex}")
        if os.path.exists(tmp):
            os.remove(tmp)
        await update.message.reply_text(f"❌ Could not save: {ex}")
        return

    ud.pop("edit_pending", None)
    ud["edit_stack"] = []
    syntax = python_syntax_note(rel, new_all)
    intro = (f"✅ <b>Saved.</b> Lines {s + 1}–{s + len(pend['new'])} updated."
             if pend["new"] else f"✅ <b>Saved.</b> {e - s} line(s) removed.")
    if syntax:
        intro += "\n" + syntax
    intro += "\nRestart the bot to apply the change."
    await show_edit_view(update, context, start=s, intro=intro, offer_restart=True)

async def edit_undo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    ud = context.user_data
    target = edit_target(ud)
    if not target:
        await update.message.reply_text("❌ File not found.")
        return
    rel, path = target
    bak = path + ".bak"
    if not os.path.exists(bak):
        await show_edit_view(update, context, intro="ℹ️ There is no previous version to restore.")
        return
    tmp = path + ".undo.tmp"
    try:
        shutil.copy2(bak, tmp)
        shutil.copy2(path, bak)       # swap, so Undo can be undone again
        os.replace(tmp, path)
    except Exception as ex:
        if os.path.exists(tmp):
            os.remove(tmp)
        await update.message.reply_text(f"❌ Could not restore: {ex}")
        return
    await show_edit_view(
        update, context,
        intro="↩️ <b>Previous version restored.</b> Tap Undo again to go back to the version before.",
        offer_restart=True
    )

async def edit_goto_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE):
    ud = context.user_data
    target = edit_target(ud)
    if not target:
        return
    try:
        lines, _, _, _ = await asyncio.to_thread(load_text_lines, target[1])
    except ValueError as e:
        await update.message.reply_text(f"❌ {e}")
        return
    ud["mode"] = "edit_goto"
    ud["view"] = "edit_goto"
    ud["edit_total"] = len(lines)
    await update.message.reply_text(
        f"🔢 Send a line number (1–{max(1, len(lines))}).",
        reply_markup=keyboard_from_rows([[BTN_BACK]])
    )

async def edit_goto_receive(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str):
    ud = context.user_data
    if not text.strip().isdigit():
        await update.message.reply_text("❌ Please send a number.")
        return
    number = max(1, min(int(text.strip()), max(1, ud.get("edit_total", 1))))
    ud["edit_stack"] = []
    await show_edit_view(update, context, start=((number - 1) // EDIT_CHUNK) * EDIT_CHUNK)

async def handle_edit_buttons(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str, view: str) -> bool:
    """Buttons of the editor's viewer and preview screens. Returns True if consumed."""
    ud = context.user_data
    if view == "edit_view":
        if text == BTN_EDIT_NEXT:
            if ud.get("edit_end", 0) >= ud.get("edit_n", 0):
                await show_edit_view(update, context, intro="ℹ️ You're at the end of the file.", in_place=True)
            else:
                ud.setdefault("edit_stack", []).append(ud.get("edit_start", 0))
                await show_edit_view(update, context, start=ud.get("edit_end", 0), in_place=True)
            return True
        if text == BTN_EDIT_PREV:
            if ud.get("edit_start", 0) <= 0:
                await show_edit_view(update, context, intro="ℹ️ You're at the start of the file.", in_place=True)
            else:
                stack = ud.setdefault("edit_stack", [])
                start = stack.pop() if stack else max(0, ud.get("edit_start", 0) - EDIT_CHUNK)
                await show_edit_view(update, context, start=start, in_place=True)
            return True
        if text == BTN_EDIT_LINES:
            await edit_start_editing(update, context)
            return True
        if text == BTN_EDIT_REMOVE:
            target = edit_target(ud)
            if target:
                if ud.get("edit_n", 0) == 0:
                    await show_edit_view(update, context, intro="ℹ️ Nothing to remove.")
                    return True
                try:
                    _, _, _, data = await asyncio.to_thread(load_text_lines, target[1])
                    ud["edit_sig"] = sha1_hex(data)
                    ud["edit_norm"] = 0
                    await show_edit_preview(update, context, [])
                except ValueError as e:
                    await update.message.reply_text(f"❌ {e}")
            return True
        if text == BTN_EDIT_GOTO:
            await edit_goto_prompt(update, context)
            return True
        if text == BTN_EDIT_UNDO:
            await edit_undo(update, context)
            return True
    if view == "edit_confirm":
        if text == BTN_EDIT_SAVE:
            await edit_save(update, context)
            return True
        if text == BTN_EDIT_FIX:
            pend = ud.get("edit_pending")
            target = edit_target(ud)
            if pend and target:
                lines, _, _, _ = await asyncio.to_thread(load_text_lines, target[1])
                old = lines[ud["edit_start"]:ud["edit_end"]]
                fixed, _ = edge_fix(old, pend["new"])
                await show_edit_preview(update, context, fixed)
            return True
    return False

# --------------------------- back navigation ------------------------------

async def nav_back(update: Update, context: ContextTypes.DEFAULT_TYPE):
    ud = context.user_data
    view = ud.get("view")
    bot_name = ud.get("bot")
    ud["mode"] = None

    if not bot_name or view is None:
        await display_bots_list(update, context)
    elif view in ("backup_dl_pick", "backup_imp_pick", "backup_import"):
        await show_backup_menu(update, context)
    elif view == "files":
        rel = ud.get("files_dir", "")
        if rel:
            ud["files_dir"] = os.path.dirname(rel)
            ud["files_page"] = 0
            await show_files(update, context)
        else:
            await show_bot_dashboard(update, context, bot_name)
    elif view == "edit_view":
        await show_file_actions(update, context, ud.get("sel_file"))
    elif view in ("edit_wait", "edit_goto", "edit_confirm"):
        await show_edit_view(update, context)
    elif view in ("file", "file_change", "file_del_confirm"):
        await show_files(update, context)
    else:  # backup menu, or anything else -> bot dashboard
        await show_bot_dashboard(update, context, bot_name)

# ------------------------------ terminal ----------------------------------

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")

# Commands that need a typed "yes" before they run
DANGEROUS_RE = [re.compile(p, re.IGNORECASE) for p in (
    r"\brm\s+(?:-\S+\s+)*-\S*[rR]\S*\s+(?:-\S+\s+)*(?:/\*?|~/?\*?|\*|\.\.?/?|\$HOME/?\*?)(?:\s|$|;|&|\|)",
    r"\bmkfs(?:\.\w+)?\b",
    r"\bdd\b.*\bof=/dev/",
    r":\(\)\s*\{.*\};\s*:",
    r">\s*/dev/(?:sd|nvme|vd|hd)\w*",
    r"\b(?:shutdown|reboot|poweroff|halt)\b",
    r"\b(?:chmod|chown)\s+-R\s+\S+\s+/(?:\s|$)",
    r"\b(?:pkill|killall)\b",
    r"\bkill\s+-9\s+-?1(?:\s|$)",
)]

def is_dangerous(cmd: str) -> bool:
    return any(r.search(cmd) for r in DANGEROUS_RE)

def terminal_keyboard() -> ReplyKeyboardMarkup:
    return keyboard_from_rows([[BTN_MAIN_BACK]])

def fmt_duration(sec) -> str:
    sec = int(round(sec))
    if sec < 60:
        return f"{sec}s"
    minutes, s = divmod(sec, 60)
    if minutes < 60:
        return f"{minutes}m {s:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m"

def load_term_store() -> dict:
    try:
        with open(TERMINAL_HISTORY_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}

def write_term_store(store: dict):
    try:
        with open(TERMINAL_HISTORY_FILE, "w", encoding="utf-8") as f:
            json.dump(store, f, indent=1, ensure_ascii=False)
    except Exception as e:
        logger.error(f"Could not save terminal history: {e}")

def term_save(uid: int, hist, cwd: str):
    store = load_term_store()
    entry = store.get(str(uid), {})
    entry["history"] = list(hist)[-HISTORY_MAX_LINES:]
    entry["cwd"] = cwd
    store[str(uid)] = entry
    write_term_store(store)

def set_term_open(uid: int, is_open: bool):
    """Remembers whether the terminal is open, so it survives a manager restart."""
    store = load_term_store()
    if not is_open and str(uid) not in store:
        return
    entry = store.setdefault(str(uid), {})
    entry["open"] = bool(is_open)
    write_term_store(store)

def ensure_term_loaded(ud: dict, uid: int):
    if "term_hist" not in ud or "term_cwd" not in ud:
        entry = load_term_store().get(str(uid), {})
        ud["term_hist"] = list(entry.get("history", []))
        cwd = entry.get("cwd") or config.BASE_DIR
        ud["term_cwd"] = cwd if os.path.isdir(cwd) else config.BASE_DIR

def term_append(ud: dict, uid: int, lines):
    ensure_term_loaded(ud, uid)
    hist = ud["term_hist"]
    for line in lines:
        hist.append(line if len(line) <= 800 else line[:800] + " …")
    del hist[:-HISTORY_MAX_LINES]
    term_save(uid, hist, ud["term_cwd"])

def clean_output(text: str) -> str:
    text = ANSI_RE.sub("", text)
    return text.replace("\r\n", "\n").replace("\r", "\n")

def build_console(lines, running: bool = False, elapsed: float = 0, note: str = "") -> str:
    """The console message: just the last CONSOLE_LINES lines (no header), plus a live status line
    while a command runs. Always kept under Telegram's message limit."""
    footer = f"\n⏳ {fmt_duration(elapsed)}{note}" if running else ""
    shown = list(lines[-CONSOLE_LINES:])
    if not shown:
        shown = ["Send a command.", "cd · get <file> · logs <bot> [-f]", "timeout <n> <cmd> · clear · /kill"]
    budget = CONSOLE_MAX_CHARS - len(footer) - 20
    while len(shown) > 1 and len(esc("\n".join(shown))) > budget:
        shown.pop(0)
    body = "\n".join(shown)
    if len(esc(body)) > budget:  # a single enormous line: keep its tail
        cut = budget
        while cut > 10 and len(esc("…" + body[-cut:])) > budget:
            cut = int(cut * 0.8)
        body = "…" + body[-cut:]
    return f"<pre>{esc(body)}</pre>{footer}"

async def report_console_error(bot, ud: dict, chat_id: int, reason: str):
    """Logs the real reason a console update failed and tells the user (once per distinct reason)."""
    logger.error(f"Console update failed: {reason}")
    if ud.get("term_err_sent") == reason:
        return
    ud["term_err_sent"] = reason
    try:
        await bot.send_message(
            chat_id=chat_id,
            text=f"⚠️ <b>Console update failed</b>\n<code>{esc(reason)[:900]}</code>",
            parse_mode="HTML",
        )
    except Exception as e:
        logger.error(f"Could not send console error notice: {e}")

async def edit_console(bot, ud: dict, uid: int, chat_id: int, running: bool = False,
                       extra=None, final: bool = False, elapsed: float = 0, note: str = ""):
    """Edits the ONE console message. A failed live edit is reported and retried on the same
    message; a new console message is only created once per finished command."""
    ensure_term_loaded(ud, uid)
    text = build_console(ud["term_hist"] + list(extra or []), running, elapsed, note)
    msg_id = ud.get("term_msg")

    async def send_new():
        # No reply keyboard on the console: such messages are not reliably editable.
        sent = await bot.send_message(chat_id=chat_id, text=text, parse_mode="HTML")
        ud["term_msg"], ud["term_chat"], ud["term_last_text"] = sent.message_id, chat_id, text

    # Telegram asked us to slow down: skip live edits until the pause is over
    if not final and ud.get("term_pause_until", 0) > time.time():
        return

    try:
        if not msg_id:
            await send_new()
            return
        if text == ud.get("term_last_text"):
            return

        reason = None
        for _ in range(3 if final else 1):
            try:
                await bot.edit_message_text(chat_id=ud.get("term_chat", chat_id), message_id=msg_id,
                                            text=text, parse_mode="HTML")
                ud["term_last_text"] = text
                return
            except RetryAfter as e:
                wait = e.retry_after.total_seconds() if hasattr(e.retry_after, "total_seconds") else float(e.retry_after)
                reason = f"RetryAfter: {e}"
                if not final:
                    ud["term_pause_until"] = time.time() + wait + 0.5   # back off, no error spam
                    return
                await asyncio.sleep(wait + 0.5)
            except BadRequest as e:
                if "not modified" in str(e).lower():
                    ud["term_last_text"] = text
                    return
                reason = f"BadRequest: {e}"
                break
            except Exception as e:
                reason = f"{type(e).__name__}: {e}"
                break

        await report_console_error(bot, ud, chat_id, reason or "unknown error")
        if final:
            await send_new()   # once per finished command, never during live updates
    except Exception as e:
        logger.error(f"Console update crashed: {type(e).__name__}: {e}")

async def open_terminal(update: Update, context: ContextTypes.DEFAULT_TYPE):
    ud = context.user_data
    user = update.effective_user
    if not terminal_allowed(user.id):
        await update.message.reply_text("⛔ Terminal access is restricted to the Primary Owner.")
        return

    ensure_term_loaded(ud, user.id)
    ud["mode"] = "terminal"
    ud["view"] = None
    ud["term_err_sent"] = None
    set_term_open(user.id, True)

    for key in ("term_msg", "term_kb_msg"):
        old = ud.get(key)
        if old:
            try:
                await context.bot.delete_message(chat_id=ud.get("term_chat", update.effective_chat.id), message_id=old)
            except Exception:
                pass

    # The Back keyboard lives on this small message (deleting it would remove the button),
    # so the console itself carries no keyboard and stays editable.
    kb_msg = await update.message.reply_text("🖥 Terminal", reply_markup=terminal_keyboard())
    ud["term_kb_msg"] = kb_msg.message_id

    busy = bool(ud.get("term_busy"))
    elapsed = time.time() - ud.get("term_started", time.time())
    text = build_console(ud["term_hist"], busy, elapsed)
    sent = await update.message.reply_text(text, parse_mode="HTML")
    ud["term_msg"], ud["term_chat"], ud["term_last_text"] = sent.message_id, sent.chat_id, text

async def terminal_input(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str):
    """A message sent while the terminal is open: delete it and run it as a command."""
    ud = context.user_data
    user = update.effective_user
    if not terminal_allowed(user.id):
        ud["mode"] = None
        await update.message.reply_text("⛔ Terminal access denied.", reply_markup=get_main_keyboard())
        return

    chat_id = update.effective_chat.id
    try:
        await update.message.delete()
    except Exception:
        pass

    cmd = text.strip()
    if not cmd:
        return

    ensure_term_loaded(ud, user.id)
    if ud.get("term_busy"):
        term_append(ud, user.id, ["⚠️ A command is already running. Send /kill to stop it."])
        await edit_console(context.bot, ud, user.id, chat_id, running=True,
                           elapsed=time.time() - ud.get("term_started", time.time()))
        return

    # Safety guard: dangerous commands need a typed "yes"
    pending = ud.pop("term_pending", None)
    confirmed = False
    if pending is not None:
        if cmd.lower() == "yes":
            cmd, confirmed = pending, True
        else:
            term_append(ud, user.id, ["↩️ Cancelled."])
            await edit_console(context.bot, ud, user.id, chat_id, final=True)
            return
    if not confirmed and is_dangerous(cmd):
        ud["term_pending"] = cmd
        term_append(ud, user.id, [
            f"⚠️ Dangerous command: {cmd.replace(chr(10), ' ')}",
            "Send yes to run it. Anything else cancels.",
        ])
        await edit_console(context.bot, ud, user.id, chat_id, final=True)
        return

    ud["term_busy"] = True
    ud["term_killed"] = False
    ud["term_stop_reason"] = "by /kill"
    # Run in the background so the bot keeps answering (e.g. /kill, Back) during long commands
    context.application.create_task(run_terminal_command(context.bot, ud, user.id, chat_id, cmd))

async def kill_process_tree(proc):
    if proc is None or proc.returncode is not None:
        return
    try:
        if os.name == "nt":
            killer = await asyncio.create_subprocess_exec(
                "taskkill", "/F", "/T", "/PID", str(proc.pid),
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL
            )
            await killer.wait()
        else:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass

async def request_stop(ud: dict, reason: str = "by /kill") -> bool:
    """Stops whatever the terminal is running (shell command or log follow). True if something ran."""
    if not ud.get("term_busy"):
        return False
    ud["term_killed"] = True
    ud["term_stop_reason"] = reason
    proc = ud.get("term_proc")
    if proc is not None and proc.returncode is None:
        await kill_process_tree(proc)
    return True

async def kill_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/kill — stops the running terminal command."""
    user = update.effective_user
    if not terminal_allowed(user.id):
        return
    ud = context.user_data
    try:
        await update.message.delete()
    except Exception:
        pass

    if await request_stop(ud, "by /kill"):
        return
    if ud.pop("term_pending", None) is not None and ud.get("mode") == "terminal":
        term_append(ud, user.id, ["↩️ Cancelled."])
        await edit_console(context.bot, ud, user.id, update.effective_chat.id, final=True)
    elif ud.get("mode") == "terminal":
        term_append(ud, user.id, ["ℹ️ No command is running."])
        await edit_console(context.bot, ud, user.id, update.effective_chat.id, final=True)
    else:
        await context.bot.send_message(chat_id=update.effective_chat.id, text="ℹ️ No command is running.")

async def handle_unknown_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Text like '/usr/bin/ls' is seen by Telegram as a bot command; in the terminal it is a shell command."""
    if not update.message or not update.message.text:
        return
    if not is_authorized(update.effective_user.id):
        return
    mode = context.user_data.get("mode")
    if mode == "terminal":
        await terminal_input(update, context, update.message.text)
    elif mode == "edit_wait":
        await edit_receive_text(update, context, update.message.text)

def read_tail(path: str, max_lines: int):
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        size = f.tell()
        f.seek(max(0, size - 256 * 1024))
        data = f.read().decode("utf-8", errors="replace")
    return data.splitlines()[-max_lines:]

async def finalize_output(bot, ud: dict, uid: int, chat_id: int, output: str, extra_lines, send_file: bool = True):
    """Stores output in history, updates the console, and sends a .txt if it cannot fit."""
    out_lines = output.splitlines()
    needs_file = send_file and (len(out_lines) > CONSOLE_LINES or len(esc(output)) > CONSOLE_MAX_CHARS - 300)

    stored = out_lines[-200:]
    if len(out_lines) > 200:
        stored.insert(0, f"… ({len(out_lines) - 200} earlier lines omitted)")
    term_append(ud, uid, stored + list(extra_lines))
    await edit_console(bot, ud, uid, chat_id, running=False, final=True)

    if needs_file:
        try:
            await bot.send_document(
                chat_id=chat_id,
                document=io.BytesIO(output.encode("utf-8", errors="replace")),
                filename=f"output_{datetime.now().strftime('%Y%m%d_%H%M%S')}.txt",
                caption=f"📄 Full output ({len(out_lines)} lines)",
            )
        except Exception as e:
            logger.error(f"Could not send output file: {e}")

async def run_terminal_command(bot, ud: dict, uid: int, chat_id: int, cmd: str):
    """Wrapper that guarantees the busy flag is always released."""
    ud["term_started"] = time.time()
    try:
        await _run_terminal_command(bot, ud, uid, chat_id, cmd)
    except Exception as e:
        logger.exception("Terminal error")
        try:
            term_append(ud, uid, [f"💥 Internal error: {e}"])
            await edit_console(bot, ud, uid, chat_id, final=True)
        except Exception:
            pass
    finally:
        ud["term_busy"] = False
        ud["term_proc"] = None
        ud["term_killed"] = False

async def follow_log(bot, ud: dict, uid: int, chat_id: int, log_path: str, timeout_s: int):
    """`logs <bot> -f`: streams new log lines into the console until Back, /kill or the timeout."""
    loop = asyncio.get_running_loop()
    started = loop.time()
    lines = read_tail(log_path, CONSOLE_LINES)
    with open(log_path, "rb") as f:
        f.seek(0, os.SEEK_END)
        pos = f.tell()
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    buf = ""
    timed_out = False

    await edit_console(bot, ud, uid, chat_id, running=True, extra=lines[-CONSOLE_LINES:], note=" · following")
    while True:
        await asyncio.sleep(LIVE_UPDATE_INTERVAL)
        if ud.get("term_killed"):
            break
        elapsed = loop.time() - started
        if elapsed > timeout_s:
            timed_out = True
            break
        try:
            size = os.path.getsize(log_path)
        except OSError:
            size = pos
        if size < pos:          # log was truncated / rotated
            pos, buf = 0, ""
        if size > pos:
            with open(log_path, "rb") as f:
                f.seek(pos)
                data = f.read(min(size - pos, 1_000_000))
            pos += len(data)
            buf += decoder.decode(data)
            parts = clean_output(buf).split("\n")
            buf = parts.pop()   # keep an unfinished last line for the next round
            lines.extend(parts)
            del lines[:-2000]
        await edit_console(bot, ud, uid, chat_id, running=True, extra=lines[-CONSOLE_LINES:],
                           elapsed=elapsed, note=" · following")
    return lines[-CONSOLE_LINES:], timed_out

async def _run_terminal_command(bot, ud: dict, uid: int, chat_id: int, cmd: str):
    ensure_term_loaded(ud, uid)
    stripped = cmd.strip()

    # --- optional per-command timeout: `timeout 600 <command>` (s/m/h suffix allowed) ---
    timeout_s = TERMINAL_TIMEOUT
    body = stripped
    m = re.fullmatch(r"timeout\s+(\d+)([smh]?)\s+(.+)", stripped, re.IGNORECASE | re.DOTALL)
    if m:
        mult = {"": 1, "s": 1, "m": 60, "h": 3600}[m.group(2).lower()]
        timeout_s = max(1, min(int(m.group(1)) * mult, MAX_TIMEOUT))
        body = m.group(3).strip()

    # --- built-in: clear history ---
    if body.lower() in ("clear", "cls"):
        ud["term_hist"] = []
        term_save(uid, ud["term_hist"], ud["term_cwd"])
        await edit_console(bot, ud, uid, chat_id, final=True)
        return

    # The prompt shows the working directory the command ran in
    term_append(ud, uid, (f"{ud['term_cwd']} $ " + cmd.replace("\n", "\n> ")).splitlines())

    # --- built-in: cd (directory is remembered for the session) ---
    m = re.fullmatch(r"cd(?:\s+([^;&|]*))?", body)
    if m:
        arg = (m.group(1) or "").strip().strip('"').strip("'")
        target = os.path.expanduser(arg if arg else "~")
        if not os.path.isabs(target):
            target = os.path.join(ud["term_cwd"], target)
        target = os.path.abspath(target)
        if os.path.isdir(target):
            ud["term_cwd"] = target
            term_append(ud, uid, [target])
        else:
            term_append(ud, uid, [f"cd: no such directory: {arg}"])
        await edit_console(bot, ud, uid, chat_id, final=True)
        return

    # --- built-in: get <file> (sends a file from the working directory) ---
    m = re.fullmatch(r"get\s+(.+)", body, re.IGNORECASE | re.DOTALL)
    if m:
        arg = m.group(1).strip().strip('"').strip("'")
        path = os.path.abspath(os.path.join(ud["term_cwd"], os.path.expanduser(arg)))
        if not os.path.isfile(path):
            term_append(ud, uid, [f"get: no such file: {arg}"])
        elif os.path.getsize(path) == 0:
            term_append(ud, uid, [f"get: file is empty: {arg}"])
        elif os.path.getsize(path) > 50 * 1024 * 1024:
            term_append(ud, uid, ["get: file is larger than Telegram's 50 MB limit"])
        else:
            try:
                with open(path, "rb") as f:
                    await bot.send_document(chat_id=chat_id, document=f, filename=os.path.basename(path),
                                            caption=f"📤 {os.path.basename(path)} ({human_size(os.path.getsize(path))})")
                term_append(ud, uid, [f"📤 Sent {os.path.basename(path)}"])
            except Exception as e:
                term_append(ud, uid, [f"get: could not send file: {e}"])
        await edit_console(bot, ud, uid, chat_id, final=True)
        return

    # --- built-in: logs <botname> [-f] ---
    m = re.fullmatch(r"logs(?:\s+(.*))?", body, re.IGNORECASE | re.DOTALL)
    if m:
        wanted = m.group(1) or ""
        follow = re.search(r"(?:^|\s)-f(?=\s|$)", wanted, re.IGNORECASE) is not None
        wanted = re.sub(r"(?:^|\s)-f(?=\s|$)", " ", wanted, flags=re.IGNORECASE).strip()
        names = [b["name"] for b in read_bots_json().get("bots", [])]
        log_path = None
        if not wanted:
            out = "Usage: logs <botname> [-f]\nBots: " + (", ".join(names) or "none")
        else:
            match = next((n for n in names if n.lower() == wanted.lower()), None)
            if not match:
                out = f"Unknown bot '{wanted}'.\nBots: " + (", ".join(names) or "none")
            else:
                log_path = os.path.join(config.LOGS_DIR, f"{match}.log")
                if not os.path.exists(log_path):
                    out, log_path = f"No log file for '{match}' yet.", None
                else:
                    out = "\n".join(read_tail(log_path, CONSOLE_LINES))

        if follow and log_path:
            lines, timed_out = await follow_log(bot, ud, uid, chat_id, log_path, timeout_s)
            extra = []
            if ud.get("term_killed"):
                extra.append(f"🛑 Stopped {ud.get('term_stop_reason', 'by /kill')}")
            elif timed_out:
                extra.append(f"⏱ Stopped after {fmt_duration(timeout_s)} (timeout)")
            await finalize_output(bot, ud, uid, chat_id, "\n".join(lines), extra, send_file=False)
        else:
            await finalize_output(bot, ud, uid, chat_id, out, [])
        return

    # --- normal shell command (async subprocess) ---
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    # make `pip` / `python` resolve to the interpreter that runs the manager
    env["PATH"] = os.path.dirname(sys.executable) + os.pathsep + env.get("PATH", "")
    kwargs = {} if os.name == "nt" else {"start_new_session": True}

    await edit_console(bot, ud, uid, chat_id, running=True)
    proc = await asyncio.create_subprocess_shell(
        body,
        cwd=ud["term_cwd"],
        stdin=asyncio.subprocess.DEVNULL,   # interactive prompts fail fast instead of hanging
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        env=env,
        **kwargs
    )
    ud["term_proc"] = proc
    if ud.get("term_killed"):               # Back or /kill arrived while the process was starting
        await kill_process_tree(proc)

    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    parts = []
    state = {"size": 0, "truncated": False}

    async def reader():
        while True:
            chunk = await proc.stdout.read(4096)
            if not chunk:
                tail = decoder.decode(b"", final=True)
                if tail:
                    parts.append(tail)
                return
            piece = decoder.decode(chunk)
            if state["size"] < MAX_CAPTURE_CHARS:
                parts.append(piece)
                state["size"] += len(piece)
            else:
                state["truncated"] = True  # keep draining so the process never blocks

    reader_task = asyncio.ensure_future(reader())
    loop = asyncio.get_running_loop()
    started = loop.time()
    timed_out = False

    while True:
        done, _ = await asyncio.wait({reader_task}, timeout=LIVE_UPDATE_INTERVAL)
        if done:
            break
        elapsed = loop.time() - started
        if elapsed > timeout_s:
            timed_out = True
            await kill_process_tree(proc)
            break
        if proc.returncode is not None:
            # command finished but a background child still holds the pipe open
            await asyncio.sleep(1)
            break
        live = clean_output("".join(parts)).splitlines()[-CONSOLE_LINES:]
        await edit_console(bot, ud, uid, chat_id, running=True, extra=live, elapsed=elapsed)

    if not reader_task.done():
        try:
            await asyncio.wait_for(asyncio.shield(reader_task), timeout=3)
        except Exception:
            reader_task.cancel()
    try:
        await asyncio.wait_for(proc.wait(), timeout=5)
    except Exception:
        pass

    output = clean_output("".join(parts))
    if state["truncated"]:
        output += "\n… [output truncated]"

    extra = []
    if ud.get("term_killed"):
        extra.append(f"🛑 Killed {ud.get('term_stop_reason', 'by /kill')}")
    elif timed_out:
        extra.append(f"⏱ Timed out after {fmt_duration(timeout_s)} — command killed")
    elif proc.returncode not in (0, None):
        extra.append(f"[exit code {proc.returncode}]")

    await finalize_output(bot, ud, uid, chat_id, output, extra)

# ------------------------- document + menu routing ------------------------

async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Receives uploads for 'Import Backup' and 'Change File'."""
    user = update.effective_user
    if not user or not is_authorized(user.id):
        return
    mode = context.user_data.get("mode")
    if mode == "import_wait":
        await do_import_backup(update, context)
    elif mode == "change_wait":
        await do_change_file(update, context)

async def route_new_features(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str) -> bool:
    """Handles every new button/state. Returns True when the message was consumed."""
    ud = context.user_data
    view = ud.get("view")

    # After a manager restart the in-memory state is gone: restore an open terminal
    if "term_checked" not in ud:
        ud["term_checked"] = True
        uid = update.effective_user.id
        if ud.get("mode") is None and terminal_allowed(uid) and load_term_store().get(str(uid), {}).get("open"):
            ensure_term_loaded(ud, uid)
            ud["mode"] = "terminal"

    # Terminal open: everything except Back is a shell command
    if ud.get("mode") == "terminal":
        if text == BTN_MAIN_BACK:
            await request_stop(ud, "— terminal closed")   # Back kills a running command
            ud.pop("term_pending", None)
            ud["mode"] = None
            set_term_open(update.effective_user.id, False)
            await update.message.reply_text("🔙 Returning to Main Menu:", reply_markup=get_main_keyboard())
            kb_id = ud.pop("term_kb_msg", None)
            if kb_id:
                try:
                    await context.bot.delete_message(chat_id=update.effective_chat.id, message_id=kb_id)
                except Exception:
                    pass
        else:
            await terminal_input(update, context, text)
        return True

    # Line editor: only the Next / Previous taps are removed (the code message is edited in place)
    if view == "edit_view" and text in (BTN_EDIT_NEXT, BTN_EDIT_PREV):
        try:
            await update.message.delete()
        except Exception:
            pass

    # Line editor: free-text input states
    if ud.get("mode") == "edit_wait" and text != BTN_BACK:
        await edit_receive_text(update, context, update.message.text)
        return True
    if ud.get("mode") == "edit_goto" and text != BTN_BACK:
        await edit_goto_receive(update, context, text)
        return True

    if text == BTN_TERMINAL:
        await open_terminal(update, context)
        return True

    # File browser entries / paging
    if view == "files":
        fmap = ud.get("files_map", {})
        if text in fmap:
            kind, rel = fmap[text]
            if kind == "dir":
                ud["files_dir"] = rel
                ud["files_page"] = 0
                await show_files(update, context)
            else:
                await show_file_actions(update, context, rel)
            return True
        if text == BTN_PREV:
            await show_files(update, context, page=ud.get("files_page", 0) - 1)
            return True
        if text == BTN_NEXT:
            await show_files(update, context, page=ud.get("files_page", 0) + 1)
            return True

    # Database pickers
    if view in ("backup_dl_pick", "backup_imp_pick") and text.startswith("🗄 "):
        rel = text[len("🗄 "):].strip()
        if rel in ud.get("db_list", []):
            if view == "backup_dl_pick":
                await send_db_backup(update, context, rel)
            else:
                await begin_import(update, context, rel)
        return True

    if text == BTN_BACK:
        await nav_back(update, context)
        return True

    # Entry points from the bot dashboard
    if text.startswith(BTN_BACKUP):
        bot_name = text[len(BTN_BACKUP):].strip()
        if bot_registered(bot_name):
            ud["bot"] = bot_name
            await show_backup_menu(update, context)
        return True

    if text.startswith(BTN_FILES):
        bot_name = text[len(BTN_FILES):].strip()
        if bot_registered(bot_name):
            ud["bot"] = bot_name
            ud["files_dir"] = ""
            ud["files_page"] = 0
            await show_files(update, context)
        return True

    # Backup menu
    if view == "backup" and text == BTN_DOWNLOAD:
        await backup_download_click(update, context)
        return True
    if view == "backup" and text == BTN_IMPORT:
        await backup_import_click(update, context)
        return True

    # File actions
    if view == "file":
        if text == BTN_FILE_DOWNLOAD:
            await download_selected_file(update, context)
            return True
        if text == BTN_FILE_CHANGE:
            await begin_change_file(update, context)
            return True
        if text == BTN_FILE_EDIT:
            await begin_edit_file(update, context)
            return True
        if text == BTN_FILE_DELETE:
            ud["view"] = "file_del_confirm"
            await update.message.reply_text(
                f"⚠️ <b>Delete this file?</b>\n<code>{esc(ud.get('sel_file', ''))}</code>\nThis cannot be undone.",
                parse_mode="HTML",
                reply_markup=keyboard_from_rows([[BTN_YES_DELETE_FILE, BTN_CANCEL]])
            )
            return True

    # Line editor buttons
    if view in ("edit_view", "edit_confirm") and await handle_edit_buttons(update, context, text, view):
        return True

    # Confirmations
    if text == BTN_YES_DELETE_FILE:
        await delete_selected_file(update, context)
        return True

    if text.startswith(BTN_YES_DELETE_BOT):
        bot_name = text[len(BTN_YES_DELETE_BOT):].strip()
        if view == "bot_del_confirm" and ud.get("bot") == bot_name:
            await perform_bot_delete(update, context, bot_name)
        else:
            await update.message.reply_text("❌ Session expired. Tap Delete on the bot again.")
        return True

    if text == BTN_CANCEL and view in ("bot_del_confirm", "file_del_confirm", "edit_confirm"):
        if view == "bot_del_confirm" and ud.get("bot"):
            await show_bot_dashboard(update, context, ud["bot"])
        elif view == "edit_confirm":
            await show_edit_view(update, context)
        elif view == "file_del_confirm" and ud.get("sel_file"):
            await show_file_actions(update, context, ud["sel_file"])
        else:
            await display_bots_list(update, context)
        return True

    return False


def main():
    if not config.BOT_TOKEN or config.BOT_TOKEN == "YOUR_MANAGER_BOT_TOKEN_HERE":
        print("[ERROR] BOT_TOKEN is missing. Copy .env.example to .env and fill it in.")
        return
    if not config.ADMIN_ID:
        print("[ERROR] ADMIN_ID is missing or invalid. Set your numeric Telegram ID in .env.")
        return

    app = Application.builder().token(config.BOT_TOKEN).build()

    # Add Bot Conversation Handler (2 Steps: Name -> ZIP)
    add_bot_conv = ConversationHandler(
        entry_points=[MessageHandler(filters.Regex("^➕ Add Bot$"), add_bot_start)],
        states={
            WAITING_BOT_NAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, process_bot_name)],
            WAITING_ZIP: [MessageHandler(filters.Document.ALL, process_zip_file)]
        },
        fallbacks=[CommandHandler("cancel", cancel_config)]
    )

    # Add User Conversation Handler
    add_user_conv = ConversationHandler(
        entry_points=[MessageHandler(filters.Regex("^➕ Add User$"), add_user_start)],
        states={
            WAITING_ADD_USER: [MessageHandler(filters.TEXT & ~filters.COMMAND, process_add_user)]
        },
        fallbacks=[CommandHandler("cancel", cancel_config)]
    )

    # Remove User Conversation Handler
    remove_user_conv = ConversationHandler(
        entry_points=[MessageHandler(filters.Regex("^➖ Remove User$"), remove_user_start)],
        states={
            WAITING_REMOVE_USER: [MessageHandler(filters.TEXT & ~filters.COMMAND, process_remove_user)]
        },
        fallbacks=[CommandHandler("cancel", cancel_config)]
    )

    app.add_handler(CommandHandler("start", start))
    app.add_handler(add_bot_conv)
    app.add_handler(add_user_conv)
    app.add_handler(remove_user_conv)
    app.add_handler(CommandHandler("kill", kill_command))
    app.add_handler(MessageHandler(filters.Document.ALL, handle_document))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_main_menu))
    app.add_handler(MessageHandler(filters.COMMAND, handle_unknown_command))

    print("🚀 Manager Bot Running...")
    app.run_polling()

if __name__ == "__main__":
    main()