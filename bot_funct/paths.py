from __future__ import annotations
from pathlib import Path
BASE_DIR = Path(__file__).resolve().parent.parent
CFG_DIR = BASE_DIR / 'cfg'
CONFIG_PATH = CFG_DIR / 'config_torgi.txt'
URL_LIST_PATH = CFG_DIR / 'URL_List.txt'
ENV_PATH = CFG_DIR / '.env'
ENV_EXAMPLE_PATH = CFG_DIR / '.env.example'
ENV_PATH_ROOT = BASE_DIR / '.env'
INBOX_PATH = CFG_DIR / 'inbox.jsonl'
STOP_FLAG_PATH = CFG_DIR / '.stop_requested'
RUN_FLAG_PATH = CFG_DIR / '.run_requested'
LOCK_PATH = CFG_DIR / '.torgi_main.lock'
LOGS_DIR = BASE_DIR / 'logs'
LOG_PATH = LOGS_DIR / 'torgi_bot.log'
DB_PATH = BASE_DIR / 'db_lots.db'
SENT_DB_PATH = BASE_DIR / 'sent_lots.db'
BROWSER_PROFILE_DIR = BASE_DIR / 'browser_profile'
DASHBOARD_DIR = BASE_DIR / 'dashboard'

def ensure_runtime_dirs() -> None:
    CFG_DIR.mkdir(parents=True, exist_ok=True)
    LOGS_DIR.mkdir(parents=True, exist_ok=True)

