import configparser, logging, sys, threading, time
from pathlib import Path
from typing import Optional, Callable
import requests
from commands import dispatch, Ctx, Responder
logger = logging.getLogger(__name__)
try:
    from paths import BASE_DIR as _BASE_DIR, CONFIG_PATH as _CFG_PATH, DB_PATH as _DB_P, LOGS_DIR, RUN_FLAG_PATH, STOP_FLAG_PATH
    _BASE_DIR = Path(_BASE_DIR)
    _DEFAULT_CONFIG = str(_CFG_PATH)
    _DEFAULT_DB = str(_DB_P)
    _STOP_FLAG_FILE = str(STOP_FLAG_PATH)
    _RUN_FLAG_FILE = Path(RUN_FLAG_PATH)
    _LOGS_DIR = Path(LOGS_DIR)
except ImportError:
    _BASE_DIR = Path(__file__).resolve().parent.parent
    _DEFAULT_CONFIG = str(_BASE_DIR / 'cfg' / 'config_torgi.txt')
    _DEFAULT_DB = str(_BASE_DIR / 'db_lots.db')
    _STOP_FLAG_FILE = str(_BASE_DIR / 'cfg' / '.stop_requested')
    _RUN_FLAG_FILE = _BASE_DIR / 'cfg' / '.run_requested'
    _LOGS_DIR = _BASE_DIR / 'logs'

class MaxAPI:

    def __init__(self, token: str, api_base: str='https://platform-api.max.ru', timeout: int=30):
        self.token, self.api_base, self.timeout = (token, api_base.rstrip('/'), timeout)
        self.session = requests.Session()
        self._token_param = token.strip()
        self.session.headers.update({'Accept': 'application/json', 'Authorization': f'Bearer {self._token_param}'})
        tok_preview = self._token_param[:6] + '...' + self._token_param[-4:] if len(self._token_param) > 10 else '***'
        logger.info('MaxAPI: api_base=%s, token=%s', self.api_base, tok_preview)

    def get_updates(self, marker: Optional[int]=None, limit: int=100, long_poll_timeout: int=30) -> dict:
        params = {'limit': limit, 'timeout': long_poll_timeout}
        if marker is not None:
            params['marker'] = marker
        url = f'{self.api_base}/updates'
        logger.debug('MAX GET %s params=%s', url, {k: v for k, v in params.items()})
        try:
            r = self.session.get(url, params=params, timeout=long_poll_timeout + 10)
            if r.status_code == 200:
                return r.json()
            if r.status_code == 429:
                retry_after = r.headers.get('Retry-After', 'не указан')
                logger.warning('MAX get_updates 429 | Retry-After: %s\n  Request URL: %s\n  Request headers: %s\n  Response: %s', retry_after, r.request.url, dict(r.request.headers), r.text[:400])
                return {'_rate_limited': True, '_retry_after': retry_after}
            logger.warning('MAX get_updates HTTP %s\n  URL: %s\n  body: %s', r.status_code, r.request.url, r.text[:400])
        except requests.exceptions.Timeout:
            logger.debug('MAX get_updates: network timeout (нормально при long-poll), повторяем')
        except requests.RequestException as e:
            logger.warning('MAX get_updates error: %s', e)
        return {}

    def send_text(self, chat_id: str, text: str, parse_mode: str='markdown') -> bool:
        try:
            r = self.session.post(f'{self.api_base}/messages', params={'chat_id': chat_id}, json={'text': text, 'format': parse_mode}, headers={'Content-Type': 'application/json'}, timeout=self.timeout)
            if r.status_code != 200:
                logger.warning('MAX send_text HTTP %s: %s', r.status_code, r.text[:200])
            return r.status_code == 200
        except requests.RequestException as e:
            logger.warning('MAX send_text error: %s', e)
            return False

    def send_photo(self, chat_id: str, photo_url: str, caption: str) -> bool:
        try:
            r = self.session.post(f'{self.api_base}/messages', params={'chat_id': chat_id}, json={'text': caption, 'format': 'markdown', 'attachments': [{'type': 'image', 'payload': {'url': photo_url}}]}, headers={'Content-Type': 'application/json'}, timeout=self.timeout)
            return r.status_code == 200
        except requests.RequestException as e:
            logger.warning('MAX send_photo error: %s', e)
            return False

class MarkerStore:

    def __init__(self, path: str=''):
        self._path = path or str(_BASE_DIR / 'logs' / '.max_marker')

    def load(self) -> Optional[int]:
        try:
            return int(Path(self._path).read_text().strip())
        except (FileNotFoundError, ValueError):
            return None

    def save(self, marker: int):
        Path(self._path).write_text(str(marker))

def _parse_command(text: str) -> Optional[tuple]:
    text = (text or '').strip()
    if not text.startswith('/'):
        return None
    parts = text.split()
    return (parts[0].lstrip('/').lower(), parts[1:])

def _split_message(text: str, max_len: int=4000) -> list:
    if len(text) <= max_len:
        return [text]
    chunks, current, current_len = ([], [], 0)
    for line in text.splitlines(keepends=True):
        if current_len + len(line) > max_len and current:
            chunks.append(''.join(current))
            current, current_len = ([], 0)
        current.append(line)
        current_len += len(line)
    if current:
        chunks.append(''.join(current))
    return chunks

class CommandHandler:

    def __init__(self, config_path: str='', db_path: str='', channel_id: Optional[str]=None, on_run: Optional[Callable]=None):
        self.config_path = config_path or _DEFAULT_CONFIG
        self.db_path = db_path or _DEFAULT_DB
        self.on_run = on_run
        self._marker_store = MarkerStore()
        self._stop_event = threading.Event()
        cfg = configparser.ConfigParser()
        cfg.read(self.config_path, encoding='utf-8')
        self._channel_id = channel_id or cfg.get('MAX', 'channel_id', fallback='')
        self.api = MaxAPI(cfg.get('MAX', 'token', fallback=''), cfg.get('MAX', 'api_base', fallback='https://platform-api.max.ru'), cfg.getint('MAX', 'request_timeout', fallback=30))

    def poll_once(self) -> int:
        return self._process_updates(self.api.get_updates(marker=self._marker_store.load(), limit=100, long_poll_timeout=0))

    def poll_loop(self):
        logger.info('CommandHandler: запущен long-polling (MAX API timeout=30s)')
        _RATE_LIMIT_PAUSE, _ERROR_PAUSE = (60, 5)
        while not self._stop_event.is_set():
            if Path(_STOP_FLAG_FILE).exists():
                logger.info('CommandHandler: обнаружен флаг остановки')
                Path(_STOP_FLAG_FILE).unlink(missing_ok=True)
                break
            try:
                updates = self.api.get_updates(marker=self._marker_store.load(), limit=100, long_poll_timeout=30)
                if updates.get('_rate_limited'):
                    ra = updates.get('_retry_after', '')
                    try:
                        pause = max(int(str(ra).strip()), 10)
                    except (ValueError, TypeError):
                        pause = _RATE_LIMIT_PAUSE
                    logger.info('CommandHandler: ждём %d сек (Retry-After)', pause)
                    self._stop_event.wait(timeout=pause)
                    continue
                self._process_updates(updates)
            except Exception as e:
                logger.error('CommandHandler poll error: %s', e)
                self._stop_event.wait(timeout=_ERROR_PAUSE)
        logger.info('CommandHandler: polling остановлен')

    def stop(self):
        self._stop_event.set()

    def reply(self, text: str, chat_id: Optional[str]=None):
        cid = chat_id or self._channel_id
        if not cid:
            logger.warning('CommandHandler: channel_id не задан, ответ не отправлен')
            return
        for chunk in _split_message(text, 4000):
            self.api.send_text(cid, chunk)
            time.sleep(0.3)

    def _process_updates(self, updates: dict) -> int:
        items = updates.get('updates') or updates.get('messages') or []
        marker, handled = (updates.get('marker'), 0)
        for upd in items:
            msg = upd.get('message') or upd
            text = (msg.get('body') or {}).get('text') or msg.get('text') or ''
            chat_id = str(msg.get('recipient', {}).get('chat_id') or msg.get('chat_id') or self._channel_id)
            parsed = _parse_command(text)
            if not parsed:
                continue
            cmd, args = parsed
            logger.info('Команда от MAX: /%s %s', cmd, ' '.join(args))
            try:
                self._dispatch(cmd, args, chat_id)
                handled += 1
            except Exception as e:
                logger.error('Ошибка выполнения команды /%s: %s', cmd, e)
                self.reply(f'❌ Ошибка: `{e}`', chat_id)
        if marker is not None:
            self._marker_store.save(marker)
        return handled

    def _dispatch(self, cmd: str, args: list, chat_id: str):
        responder = MaxResponder(self.api, chat_id)
        ctx = Ctx(
            db_path=self.db_path,
            config_path=self.config_path,
            respond=responder,
            args=args,
            chat_id=chat_id,
            extras={'on_run': self.on_run} if self.on_run else {},
        )
        dispatch(cmd, ctx)

class MaxResponder(Responder):
    def __init__(self, api: MaxAPI, chat_id: str):
        self.api = api
        self.chat_id = chat_id

    def send(self, text: str, chat_id: str | int | None = None) -> None:
        cid = str(chat_id or self.chat_id)
        for chunk in _split_message(text, 4000):
            self.api.send_text(cid, chunk)
            time.sleep(0.3)


def main():
    _LOGS_DIR.mkdir(exist_ok=True)
    from utils import WeeklyPruningFileHandler
    _log_cfg = configparser.ConfigParser()
    _log_cfg.read(_DEFAULT_CONFIG, encoding='utf-8')
    _retention = _log_cfg.getint('LOGGING', 'retention_days', fallback=7)
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s  %(levelname)-8s  %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S',
        handlers=[
            logging.StreamHandler(sys.stdout),
            WeeklyPruningFileHandler(_LOGS_DIR / 'commander.log', retention_days=_retention, encoding='utf-8'),
        ],
    )
    logger.info('max_commander: старт автономного режима')
    on_run = None
    try:
        import importlib.util
        main_py = str(_BASE_DIR / 'torgi_main.py')
        spec = importlib.util.spec_from_file_location('torgi_main', main_py)
        if spec and spec.loader:
            mod = importlib.util.module_from_spec(spec)
            sys.path.insert(0, str(_BASE_DIR / 'bot_funct'))

            def _on_run(flags: list):
                import subprocess
                subprocess.Popen([sys.executable, str(_BASE_DIR / 'torgi_main.py'), '--once'] + list(flags or []), cwd=str(_BASE_DIR))
            on_run = _on_run
            logger.info('torgi_main.py подключён как on_run')
    except Exception as e:
        logger.warning('Не удалось подключить torgi_main: %s', e)
    CommandHandler(config_path=_DEFAULT_CONFIG, db_path=_DEFAULT_DB, on_run=on_run).poll_loop()
if __name__ == '__main__':
    main()

