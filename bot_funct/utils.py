import os
import tempfile
import configparser
import io
import logging
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

# --- СУЩЕСТВУЮЩИЕ ФУНКЦИИ utils.py ---

def load_dotenv(dotenv_path: str | None = None) -> None:
    paths_to_check = []
    if dotenv_path:
        paths_to_check.append(Path(dotenv_path))
    paths_to_check.extend([
        Path("cfg/.env"),
        Path(".env"),
        Path(__file__).resolve().parent.parent / "cfg" / ".env",
    ])
    for p in paths_to_check:
        if p.is_file():
            try:
                with open(p, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line or line.startswith("#"):
                            continue
                        if "=" not in line:
                            continue
                        key, value = line.split("=", 1)
                        k = key.strip()
                        v = value.strip()
                        if k not in os.environ:
                            os.environ[k] = v
                break
            except Exception:
                pass

def parse_price(val) -> float:
    if val is None:
        return 0.0
    s = str(val).replace('\xa0', '').replace(' ', '')
    if not s or s in ('—', '-', 'None', 'null'):
        return 0.0
    m = re.search(r'(-?\d+(?:[.,]\d+)?)', s)
    if not m:
        return 0.0
    try:
        return float(m.group(1).replace(',', '.'))
    except ValueError:
        return 0.0

def parse_area(val) -> float:
    if val is None:
        return 0.0
    s = str(val).replace('\xa0', '').replace(' ', '').replace(',', '.')
    if not s or s in ('—', '-', 'None', 'null'):
        return 0.0
    try:
        return float(s)
    except ValueError:
        m = re.search('(\\d+(?:\\.\\d+)?)', s)
        return float(m.group(1)) if m else 0.0

def norm_price_str(raw) -> str:
    p = parse_price(raw)
    if p <= 0 and (raw is None or str(raw).strip() in ('', '—', '0')):
        return '0'
    if p <= 0:
        return str(raw) if raw is not None else '0'
    if p == int(p):
        return str(int(p))
    return str(p)

_STREET_TYPE_NORM = {'улица': 'улица', 'ул.': 'улица', 'ул': 'улица', 'проспект': 'проспект', 'пр-т': 'проспект', 'пр-кт': 'проспект', 'просп.': 'проспект', 'пр.': 'проспект', 'переулок': 'переулок', 'пер.': 'переулок', 'пер': 'переулок', 'шоссе': 'шоссе', 'ш.': 'шоссе', 'ш': 'шоссе', 'бульвар': 'бульвар', 'б-р': 'бульвар', 'набережная': 'набережная', 'наб.': 'набережная', 'площадь': 'площадь', 'пл.': 'площадь', 'пл': 'площадь', 'проезд': 'проезд', 'пр-д': 'проезд', 'микрорайон': 'микрорайон', 'мкр.': 'микрорайон', 'м-н': 'микрорайон', 'снт': 'СНТ', 'днт': 'ДНТ', 'онт': 'ОНТ', 'тер.': 'территория', 'территория': 'территория', 'садоводческое некоммерческое товарищество': 'СНТ', 'дачное некоммерческое партнерство': 'ДНП'}
_STREET_ABBR = {'улица': 'ул.', 'проспект': 'пр-т', 'переулок': 'пер.', 'шоссе': 'ш.', 'бульвар': 'б-р', 'набережная': 'наб.', 'площадь': 'пл.', 'проезд': 'пр-д', 'микрорайон': 'мкр.', 'СНТ': 'СНТ', 'ДНТ': 'ДНТ', 'ОНТ': 'ОНТ', 'территория': 'тер.', 'ДНП': 'ДНП', 'район': 'р-н'}
_GARBAGE_PHRASES = ('Купить лот через агента', 'Заказать осмотр', 'Заказать отчёт', 'AI анализ', 'Подробнее', 'Участвовать')

def remove_garbage_from_addr(addr: str) -> str:
    if not addr:
        return addr
    result = addr
    for g in _GARBAGE_PHRASES:
        result = re.sub(g, '', result, flags=re.IGNORECASE)
    result = re.sub('[,\\s]+$', '', result)
    result = re.sub('\\s+', ' ', result).strip()
    return result

def parse_address_fields(addr: str) -> dict:
    res = {'Город': '—', 'Тип улицы': '—', 'Улица': '—', 'Дом': '—', 'Квартира': '—', 'Адрес': '—'}
    if not addr or addr == '—':
        return res
    addr = remove_garbage_from_addr(addr)
    if not addr:
        return res
    addr = re.sub('^(Россия|Российская Федерация)[,\\s]*', '', addr, re.I).strip()
    addr = re.sub('\\b[\\w\\s\\-]+?(область|обл\\.?|край|АО|округ)[,\\s]*', '', addr, re.I).strip()
    addr = re.sub('^[, ]+', '', addr).strip()
    city_match = re.search('^(?:г\\.|город)\\s*([^,]+)', addr, re.I)
    if city_match:
        res['Город'] = city_match.group(1).strip()
        addr = re.sub('^(?:г\\.|город)\\s*[^,]+[,]?\\s*', '', addr, flags=re.I).strip()
    else:
        parts = addr.split(',', 1)
        if parts:
            candidate = parts[0].strip()
            if not re.match('^\\d', candidate) and len(candidate) > 2:
                res['Город'] = candidate
                addr = parts[1].strip() if len(parts) > 1 else ''
    addr = re.sub('\\b[^,]*?(район|р-н)[^,]*?,?\\s*', '', addr, flags=re.I).strip()
    addr = re.sub('^[, ]+', '', addr).strip()
    house_match = re.search('\\b(д\\.?|дом)\\s*[№#]?\\s*(\\d+[а-яёa-z]?(?:[/\\-]\\d+[а-яёa-z]?)?)', addr, re.I)
    if house_match:
        res['Дом'] = house_match.group(2).rstrip('.,')
        addr = re.sub('\\b(д\\.?|дом)\\s*[№#]?\\s*\\d+[а-яёa-z]?(?:[/\\-]\\d+[а-яёa-z]?)?', '', addr, re.I)
    else:
        m = re.search('(\\d{2,}[а-яёa-z]?(?:[/\\-]\\d+[а-яёa-z]?)?)\\s*$', addr)
        if not m:
            m = re.search('(\\d+[а-яёa-z]?(?:[/\\-]\\d+[а-яёa-z]?)?)\\s*$', addr)
        if m:
            candidate = m.group(1)
            if len(candidate) == 1:
                other_nums = re.findall('\\b\\d{2,}\\b', addr)
                if other_nums:
                    candidate = max(other_nums, key=len)
            res['Дом'] = candidate
            addr = re.sub('\\s*\\d+[а-яёa-z]?(?:[/\\-]\\d+[а-яёa-z]?)?\\s*$', '', addr)
    flat_match = re.search('(?:кв\\.?|квартира|пом\\.?|помещение)\\s*[№#]?\\s*(\\d+)', addr, re.I)
    if flat_match:
        res['Квартира'] = flat_match.group(1)
        addr = re.sub('(?:кв\\.?|квартира|пом\\.?|помещение)\\s*[№#]?\\s*\\d+', '', addr, flags=re.I)
    street_raw = re.sub('[,\\"\']+', ' ', addr).strip()
    street_raw = re.sub('\\s+', ' ', street_raw).strip()
    if street_raw:
        matched_type = None
        matched_name = None
        for abbr, norm in _STREET_TYPE_NORM.items():
            if re.match(f'^{re.escape(abbr)}\\.?[\\s]+', street_raw, re.I):
                matched_type = norm
                matched_name = re.sub(f'^{re.escape(abbr)}\\.?[\\s]+', '', street_raw, flags=re.I).strip()
                break
            if re.search(f'[\\s]+{re.escape(abbr)}\\.?$', street_raw, re.I):
                matched_type = norm
                matched_name = re.sub(f'[\\s]+{re.escape(abbr)}\\.?$', '', street_raw, flags=re.I).strip()
                break
        if matched_type:
            res['Тип улицы'] = matched_type
            res['Улица'] = matched_name
        else:
            res['Тип улицы'] = 'улица'
            res['Улица'] = street_raw
        type_lower = res['Тип улицы'].lower()
        if type_lower in res['Улица'].lower():
            res['Улица'] = re.sub(f'^{re.escape(type_lower)}\\s+', '', res['Улица'], flags=re.I).strip()
            res['Улица'] = re.sub(f'\\s+{re.escape(type_lower)}$', '', res['Улица'], flags=re.I).strip()
    addr_parts = []
    if res['Город'] != '—':
        addr_parts.append(f'г. {res['Город']}')
    if res['Улица'] not in ('—', ''):
        abbr = _STREET_ABBR.get(res['Тип улицы'], res['Тип улицы'] if res['Тип улицы'] != '—' else '')
        addr_parts.append(f'{abbr} {res['Улица']}'.strip())
    if res['Дом'] != '—':
        addr_parts.append(f'д. {res['Дом']}')
    if res['Квартира'] != '—':
        addr_parts.append(f'кв. {res['Квартира']}')
    res['Адрес'] = ', '.join(addr_parts) if addr_parts else addr[:200] if addr else '—'
    return res


# --- НОВЫЕ ФУНКЦИИ utils.py ---

def atomic_write_text(path: str, text: str) -> None:
    """Атомарная запись в файл для предотвращения повреждения данных (race condition)."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            f.write(text)
        os.replace(tmp, str(p))
    except Exception:
        Path(tmp).unlink(missing_ok=True)
        raise

def try_acquire_run_flag(path: str | Path) -> bool:
    """Атомарное создание флага блокировки на уровне ОС."""
    try:
        fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.close(fd)
        return True
    except FileExistsError:
        return False

class AppConfig:
    """Singleton для кэширования конфигурации."""
    _cfg = None
    _mtime = 0
    _path = ""

    @classmethod
    def get(cls, path: str) -> configparser.ConfigParser:
        try:
            current_mtime = os.path.getmtime(path)
        except OSError:
            current_mtime = 0

        # Читаем файл, только если он изменился на диске или еще не загружен
        if cls._cfg is None or current_mtime != cls._mtime or cls._path != path:
            cls._cfg = configparser.ConfigParser()
            cls._cfg.read(path, encoding='utf-8')
            cls._mtime = current_mtime
            cls._path = path
            
        return cls._cfg

    @classmethod
    def write(cls, section: str, key: str, value: str):
        """Атомарная запись и мгновенное обновление кэша."""
        cfg = cls.get(cls._path)
        if not cfg.has_section(section):
            cfg.add_section(section)
        cfg.set(section, key, value)
        
        with io.StringIO() as f:
            cfg.write(f)
            text = f.getvalue()
            
        atomic_write_text(cls._path, text)
        cls._mtime = os.path.getmtime(cls._path)


_LOG_DATE_RE = re.compile(r'^(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})\b')


def prune_log_file(log_path: str | Path, days: int = 7) -> int:
    """Оставляет в лог-файле только записи за последние `days` дней."""
    p = Path(log_path)
    if not p.is_file():
        return 0
    cutoff = datetime.now() - timedelta(days=days)
    kept: list[str] = []
    dropped = 0
    keep_current = False

    try:
        with open(p, 'r', encoding='utf-8', errors='replace') as f:
            for line in f:
                m = _LOG_DATE_RE.match(line)
                if m:
                    try:
                        line_dt = datetime.strptime(m.group(1), '%Y-%m-%d %H:%M:%S')
                        keep_current = line_dt >= cutoff
                    except ValueError:
                        pass
                if keep_current:
                    kept.append(line)
                else:
                    dropped += 1
    except OSError:
        return 0

    if dropped == 0:
        return 0

    try:
        atomic_write_text(str(p), ''.join(kept))
        return dropped
    except OSError:
        return 0


class WeeklyPruningFileHandler(logging.FileHandler):
    """FileHandler, удаляющий записи старше retention_days при старте и при смене дня."""

    def __init__(self, filename: str | Path, retention_days: int = 7, encoding: str = 'utf-8', **kwargs):
        self.retention_days = max(1, int(retention_days))
        self._last_prune_date = datetime.now().date()
        prune_log_file(filename, days=self.retention_days)
        super().__init__(str(filename), mode='a', encoding=encoding, **kwargs)

    def emit(self, record: logging.LogRecord) -> None:
        today = datetime.now().date()
        if today != self._last_prune_date:
            self._last_prune_date = today
            try:
                if self.stream:
                    self.flush()
                    self.stream.close()
                    self.stream = None
                prune_log_file(self.baseFilename, days=self.retention_days)
                self.stream = self._open()
            except Exception:
                if self.stream is None:
                    self.stream = self._open()
        super().emit(record)
