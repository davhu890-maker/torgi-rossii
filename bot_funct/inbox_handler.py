import json
import logging
import os
import re
import sqlite3
import tempfile
import time
from pathlib import Path
from typing import Optional
from utils import AppConfig

# Импорт системы команд
from commands import dispatch, Ctx, Responder
from max_sender import load_config, MaxSender

logger = logging.getLogger(__name__)

# --- ОБНОВЛЕННЫЕ ПУТИ ---
try:
    from paths import BASE_DIR as _BASE, CONFIG_PATH as _CFG, INBOX_PATH as _INBOX, STOP_FLAG_PATH as _STOP
    _BASE = Path(_BASE)
    INBOX_PATH = str(_INBOX)
    CONFIG_PATH = str(_CFG)
    STOP_FLAG_PATH = str(_STOP)
except ImportError:
    _BASE = Path(__file__).resolve().parent.parent
    INBOX_PATH = str(_BASE / 'cfg' / 'inbox.jsonl')
    CONFIG_PATH = str(_BASE / 'cfg' / 'config_torgi.txt')
    STOP_FLAG_PATH = str(_BASE / 'cfg' / '.stop_requested')

INBOX_WAIT_SEC = 30 * 60
INBOX_POLL_SEC = 10

def _read_inbox_lines() -> list:
    p = Path(INBOX_PATH)
    if not p.exists():
        return []
    result = []
    with open(p, encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                result.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    return result

def _write_inbox_lines(lines: list):
    p = Path(INBOX_PATH)
    p.parent.mkdir(exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=str(p.parent), suffix='.tmp', prefix='inbox_')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            for rec in lines:
                f.write(json.dumps(rec, ensure_ascii=False) + '\n')
        os.replace(tmp_path, str(p))
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise

def _remove_message_from_inbox(message_id: str):
    lines = _read_inbox_lines()
    kept = [rec for rec in lines if rec.get('message_id') != message_id]
    if len(kept) < len(lines):
        _write_inbox_lines(kept)
        logger.debug('inbox: удалена строка message_id=%s', message_id)

def _get_new_messages(seen_ids: set) -> list:
    messages = []
    for rec in _read_inbox_lines():
        if rec.get('type') != 'message':
            continue
        mid = rec.get('message_id')
        if not mid or mid in seen_ids:
            continue
        if not rec.get('text', '').strip().startswith('/'):
            continue
        messages.append(rec)
    messages.sort(key=lambda m: m.get('timestamp', ''))
    return messages

def set_stop_flag():
    Path(STOP_FLAG_PATH).touch()
    logger.info('🛑 Флаг остановки установлен')

def clear_stop_flag():
    p = Path(STOP_FLAG_PATH)
    if p.exists():
        p.unlink()

def stop_requested() -> bool:
    return Path(STOP_FLAG_PATH).exists()

# --- СИСТЕМА КОМАНД ---

class InboxResponder(Responder):
    def __init__(self, config_path: str):
        self.config_path = config_path
        self.cfg = load_config(config_path)
        self.sender = MaxSender(self.cfg)

    def send(self, text: str, chat_id: str | int | None = None) -> None:
        target = str(chat_id) if chat_id else self.cfg['channel_id']
        orig = self.sender.channel_id
        self.sender.channel_id = target
        try:
            self.sender.send_text(text)
        except Exception as e:
            logger.warning('Не удалось отправить ответ в MAX: %s', e)
        finally:
            self.sender.channel_id = orig

class NullResponder(Responder):
    # Заглушка: отправка ответов отключена (send_replies=False)
    def send(self, text: str, chat_id: str | int | None = None) -> None:
        pass


def _handle_message(msg: dict, db_path: str, config_path: str, send_replies: bool) -> str:
    raw_text = msg.get('text', '').strip()
    parts = raw_text.split()
    if not parts: return ""
    
    cmd_key = parts[0].lstrip('/').lower()
    args = parts[1:]
    chat_id = msg.get('chat_id')
    
    logger.info('📥 Команда (Inbox): /%s %s', cmd_key, args)
    
    responder = InboxResponder(config_path) if send_replies else NullResponder()
    
    ctx = Ctx(
        db_path=db_path,
        config_path=config_path,
        respond=responder,
        args=args,
        chat_id=chat_id
    )
    
    dispatch(cmd_key, ctx)
    _remove_message_from_inbox(msg['message_id'])
    return f"/{cmd_key}"

def process_inbox(db_path: str, config_path: str, send_replies: bool=True, wait_sec: int=INBOX_WAIT_SEC, poll_sec: int=INBOX_POLL_SEC) -> list:
    Path(INBOX_PATH).parent.mkdir(exist_ok=True)
    seen_ids, found_commands = (set(), [])
    initial = _get_new_messages(seen_ids)
    if initial:
        for msg in initial:
            found_commands.append(_handle_message(msg, db_path, config_path, send_replies))
            seen_ids.add(msg['message_id'])
        if stop_requested():
            logger.info('inbox: /stop — выход из ожидания')
            return found_commands
    elif wait_sec <= 0:
        logger.debug('inbox: нет новых команд')
        return []
    if wait_sec <= 0:
        return found_commands
    
    deadline = time.monotonic() + wait_sec
    while time.monotonic() < deadline:
        if stop_requested():
            logger.info('inbox: /stop — выход из ожидания')
            break
        
        time.sleep(poll_sec)
        
        try:
            new_msgs = _get_new_messages(seen_ids)
        except Exception as e:
            logger.warning('inbox: ошибка чтения очереди: %s', e)
            continue
            
        if new_msgs:
            for msg in new_msgs:
                found_commands.append(_handle_message(msg, db_path, config_path, send_replies))
                seen_ids.add(msg['message_id'])
            
            if stop_requested() or '/run' in found_commands:
                logger.info('inbox: получена команда перезапуска/остановки')
                break
            deadline = time.monotonic() + wait_sec
            
    logger.info('✅ inbox: ожидание завершено. Всего команд: %d', len(found_commands))
    return found_commands
