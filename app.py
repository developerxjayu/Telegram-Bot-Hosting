import json
import os
import sys
import time
import subprocess
import asyncio
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
BOTS_DIR = os.path.join(BASE_DIR, "bots")
BOTS_JSON = os.path.join(BASE_DIR, "bots.json")
COMMANDS_JSON = os.path.join(BASE_DIR, "commands.json")
LOGS_DIR = os.path.join(BASE_DIR, "logs")

# Subprocess tracker: { "bot_name": Popen_Object }
processes = {}

# Circuit breaker failure counter: { "bot_name": consecutive_failure_count }
failure_counts = {}
MAX_RETRY_LIMIT = 5

os.makedirs(LOGS_DIR, exist_ok=True)
os.makedirs(BOTS_DIR, exist_ok=True)

def load_bots():
    """Loads the main bots registry JSON file."""
    if not os.path.exists(BOTS_JSON):
        data = {"bots": [{"name": "manager_bot", "enabled": True, "crashed": False}]}
        with open(BOTS_JSON, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=4)
        return data
    try:
        with open(BOTS_JSON, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        print(f"[Runner Error] Loading bots.json: {e}")
        return {"bots": []}

def save_bots(data):
    """Saves updated status back to bots.json."""
    try:
        with open(BOTS_JSON, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=4)
    except Exception as e:
        print(f"[Runner Error] Saving bots.json: {e}")

def start_bot(bot_name):
    """Launches a bot as an isolated unbuffered subprocess."""
    if bot_name in processes and processes[bot_name].poll() is None:
        print(f"[Runner] Bot '{bot_name}' is already running.")
        return

    bot_folder = os.path.join(BOTS_DIR, bot_name)
    script_path = os.path.join(bot_folder, "app.py")

    if not os.path.exists(script_path):
        print(f"[Runner Error] Cannot start '{bot_name}': app.py missing at {script_path}")
        return

    log_path = os.path.join(LOGS_DIR, f"{bot_name}.log")
    
    # Write session header timestamp into log file
    with open(log_path, "a", encoding="utf-8") as f:
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        f.write(f"\n\n========================================\n")
        f.write(f"🚀 [RUNNER SESSION START] Bot '{bot_name}' starting at {timestamp}\n")
        f.write(f"========================================\n\n")

    log_file = open(log_path, "a", encoding="utf-8")

    # Start process with python '-u' flag for unbuffered real-time stdout/stderr
    p = subprocess.Popen(
        [sys.executable, "-u", "app.py"],
        cwd=bot_folder,
        stdout=log_file,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1
    )
    processes[bot_name] = p
    print(f"[Runner] Started bot '{bot_name}' (PID: {p.pid})")

def stop_bot(bot_name):
    """Terminates a running bot process safely."""
    if bot_name in processes:
        p = processes[bot_name]
        if p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()
            print(f"[Runner] Stopped bot '{bot_name}'")
        del processes[bot_name]

    # Append shutdown timestamp to log file
    log_path = os.path.join(LOGS_DIR, f"{bot_name}.log")
    if os.path.exists(log_path):
        with open(log_path, "a", encoding="utf-8") as f:
            timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            f.write(f"\n⏹ [RUNNER SESSION STOP] Bot '{bot_name}' stopped at {timestamp}\n")

def process_commands():
    """Reads IPC command file sent by manager_bot."""
    if not os.path.exists(COMMANDS_JSON):
        return

    try:
        with open(COMMANDS_JSON, "r", encoding="utf-8") as f:
            cmd = json.load(f)

        if not cmd or "action" not in cmd:
            return

        action = cmd.get("action")
        bot_name = cmd.get("bot")

        print(f"[Runner] Executing Command: {action} on '{bot_name}'")

        if action in ["start", "restart"]:
            # Reset failure count on manual start/restart
            failure_counts[bot_name] = 0

        if action == "start":
            start_bot(bot_name)
        elif action == "stop":
            stop_bot(bot_name)
        elif action == "restart":
            stop_bot(bot_name)
            time.sleep(1)
            start_bot(bot_name)
        elif action == "delete":
            stop_bot(bot_name)
            failure_counts.pop(bot_name, None)

        # Clear IPC command buffer
        with open(COMMANDS_JSON, "w", encoding="utf-8") as f:
            json.dump({}, f)

    except Exception as e:
        print(f"[Runner Error] Processing commands.json: {e}")

async def main_loop():
    print("========================================")
    print("🚀 Starting Multi-Bot Subprocess Supervisor")
    print("========================================")

    # Launch initial enabled bots
    bots_data = load_bots()
    for bot in bots_data.get("bots", []):
        if bot.get("enabled", False):
            start_bot(bot["name"])

    while True:
        process_commands()

        # Monitor process health and enforce restart thresholds
        bots_data = load_bots()
        data_changed = False

        for bot in bots_data.get("bots", []):
            name = bot["name"]
            enabled = bot.get("enabled", False)

            if enabled:
                # Check if process is dead or was never started
                if name not in processes or processes[name].poll() is not None:
                    current_fails = failure_counts.get(name, 0) + 1
                    failure_counts[name] = current_fails

                    print(f"[Runner Warning] Bot '{name}' stopped unexpectedly (Attempt {current_fails}/{MAX_RETRY_LIMIT}).")

                    if current_fails <= MAX_RETRY_LIMIT:
                        print(f"[Runner] Attempting auto-restart ({current_fails}/{MAX_RETRY_LIMIT})...")
                        start_bot(name)
                    else:
                        print(f"[CRITICAL] Bot '{name}' reached max crash limit ({MAX_RETRY_LIMIT}). Disabling to prevent CPU load.")
                        bot["enabled"] = False
                        bot["crashed"] = True
                        data_changed = True

                        # Log critical crash alert to bot log file
                        log_path = os.path.join(LOGS_DIR, f"{name}.log")
                        with open(log_path, "a", encoding="utf-8") as f:
                            timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                            f.write(f"\n⚠️ [CRITICAL ERROR] Bot crashed {MAX_RETRY_LIMIT} times continuously. Auto-restart disabled at {timestamp} to save server CPU.\n")

        if data_changed:
            save_bots(bots_data)

        await asyncio.sleep(2)

if __name__ == "__main__":
    try:
        asyncio.run(main_loop())
    except KeyboardInterrupt:
        print("[Runner] Shutting down all running bot processes...")
        for name in list(processes.keys()):
            stop_bot(name)
