import configparser
import hashlib
import json
import logging
import sqlite3
import time
from typing import Optional
import requests
logger = logging.getLogger(__name__)

def _default_config_path() -> str:
    try:
        from paths import CONFIG_PATH
        return str(CONFIG_PATH)
    except ImportError:
        from pathlib import Path as _P
        return str(_P(__file__).resolve().parent.parent / 'cfg' / 'config_torgi.txt')

def load_config(config_path: str='') -> dict:
    import os
    from pathlib import Path as _P
    if not config_path:
        config_path = _default_config_path()
    try:
        from utils import load_dotenv
        load_dotenv()
    except Exception:
        pass
    cfg = configparser.ConfigParser()
    cfg.read(config_path, encoding='utf-8')
    sec = 'MAX'
    if not cfg.has_section(sec):
        raise ValueError(f'Секция [{sec}] не найдена в {config_path}')
    try:
        from paths import BASE_DIR as _base, SENT_DB_PATH
        _project_root = _P(_base)
        _sent_default = str(SENT_DB_PATH)
    except ImportError:
        _project_root = _P(config_path).resolve().parent.parent
        _sent_default = str(_project_root / 'sent_lots.db')
    _sent_raw = cfg.get(sec, 'sent_db', fallback=_sent_default)
    _sent_db = str(_project_root / _sent_raw) if not _P(_sent_raw).is_absolute() else _sent_raw
    token = (os.environ.get('MAX_TOKEN') or cfg.get(sec, 'token', fallback='') or '').strip()
    channel_id = (os.environ.get('MAX_CHANNEL_ID') or cfg.get(sec, 'channel_id', fallback='') or '').strip()
    if not token:
        raise ValueError('MAX token не задан: укажите MAX_TOKEN в .env или token в [MAX] конфига')
    if not channel_id:
        raise ValueError('MAX channel_id не задан: MAX_CHANNEL_ID в .env или channel_id в [MAX]')
    return {'token': token, 'channel_id': channel_id, 'api_base': cfg.get(sec, 'api_base', fallback='https://platform-api.max.ru'), 'timeout': cfg.getint(sec, 'request_timeout', fallback=30), 'retries': cfg.getint(sec, 'retry_count', fallback=3), 'retry_delay': cfg.getint(sec, 'retry_delay', fallback=5), 'sent_db': _sent_db, 'send_delay': cfg.getfloat(sec, 'send_delay', fallback=2.0), 'market_estimate': cfg.getboolean(sec, 'market_estimate', fallback=True), 'skip_insufficient_market': cfg.getboolean(sec, 'skip_insufficient_market', fallback=False)}

def _init_sent_db(db_path: str):
    with sqlite3.connect(db_path) as conn:
        conn.execute("\n            CREATE TABLE IF NOT EXISTS sent_lots (\n                lot_id    TEXT PRIMARY KEY,\n                data_hash TEXT NOT NULL,\n                sent_at   TEXT DEFAULT (datetime('now','localtime'))\n            )\n        ")

def _get_sent_hash(db_path: str, lot_id: str) -> Optional[str]:
    with sqlite3.connect(db_path) as conn:
        row = conn.execute('SELECT data_hash FROM sent_lots WHERE lot_id=?', (lot_id,)).fetchone()
    return row[0] if row else None

def _upsert_sent(db_path: str, lot_id: str, data_hash: str):
    with sqlite3.connect(db_path) as conn:
        conn.execute("\n            INSERT INTO sent_lots (lot_id, data_hash) VALUES (?,?)\n            ON CONFLICT(lot_id) DO UPDATE SET\n                data_hash=excluded.data_hash,\n                sent_at=datetime('now','localtime')\n        ", (lot_id, data_hash))

def _lot_hash(lot: dict) -> str:
    # FIX: статусные/служебные и производные (рыночные) поля не должны менять хэш —
    # иначе скрытие, смена Актуальности/Примечания или шум пересчёта рынка
    # вызывают повторный пост того же лота.
    skip = {
        'Индекс', 'created_at', 'updated_at', 'id', 'Лот', 'distance_km',
        '_market', '_db_path', 'Примечание', 'Актуальность', 'Скрыт', 'hidden_manual',
        'market_checked_at',
        # производные рыночной оценки — не данные лота
        'cost_index', 'market_m2', 'market_mid', 'market_low', 'market_high',
        'discount_pct', 'analogs_count', 'market_sources', 'avito_algorithm_m2',
    }
    data = {k: v for k, v in sorted(lot.items()) if k not in skip}
    return hashlib.md5(json.dumps(data, ensure_ascii=False, default=str).encode()).hexdigest()

def filter_new_or_changed(lots: list, sent_db: str) -> list:
    _init_sent_db(sent_db)
    result = []
    for lot in lots:
        lot_id = str(lot.get('id') or lot.get('Лот') or '')
        if not lot_id:
            continue
        if _get_sent_hash(sent_db, lot_id) != _lot_hash(lot):
            result.append(lot)
    return result

def _p(val) -> str:
    try:
        s = str(val).replace(' ', '').replace('\xa0', '')
        parts = s.split(',')
        if len(parts) == 2 and len(parts[1]) <= 2:
            s = parts[0] + '.' + parts[1]
        elif ',' in s:
            s = s.replace(',', '')
        n = float(s)
        m = n / 1000000
        return f'{m:.2f} м₽'
    except (ValueError, TypeError):
        return str(val) if val and str(val) not in ('—', 'None', '') else '—'

def _tk(val) -> str:
    try:
        n = float(str(val).replace(' ', '').replace(',', '.'))
        return f'{n:.1f} т₽/м²'
    except (ValueError, TypeError):
        return '—'

def _v(lot: dict, *keys) -> str:
    for k in keys:
        v = lot.get(k)
        if v and str(v).strip() not in ('—', '', 'None', 'null'):
            return str(v).strip()
    return '—'

def format_lot_message(lot: dict, market: Optional[dict]=None) -> str:
    lines = []
    lot_num = _v(lot, 'id', 'Лот')
    section = _v(lot, 'Секция')
    trade = _v(lot, 'Тип торгов')
    url = _v(lot, 'Ссылка')
    header = f'🏛 **[Лот №{lot_num}]({url})**'
    if section != '—' and trade != '—':
        header += f' • {section} - {trade}'
    elif section != '—':
        header += f' • {section}'
    elif trade != '—':
        header += f' • {trade}'
    lines.append(header)
    lines.append('')
    full_addr = _v(lot, 'Адрес')
    if full_addr != '—':
        full_addr = full_addr.replace('г. Ростов-на-Дону', 'г. РнД').replace('Ростов-на-Дону', 'РнД')
        lines.append(f'📍 {full_addr}')
    plosh = _v(lot, 'Площ')
    etazh = _v(lot, 'Этаж')
    etazhei = _v(lot, 'Этажей')
    param_str = f'📐 *S:* **{plosh} м²**  |  🏢 *Этаж:* **{etazh}/{etazhei}**'
    lines.append(param_str)
    lines.append('')
    cena = _v(lot, 'Цена')
    data_t = _v(lot, 'Дата')
    if cena != '—':
        sm2 = _v(lot, 'Sm2')
        if sm2 == '—' and plosh != '—':
            from utils import parse_price, parse_area
            p_val, a_val = parse_price(cena), parse_area(plosh)
            if p_val > 0 and a_val > 0:
                sm2 = str(round(p_val / a_val / 1000, 1))
        price_line = f'💰 *Цена:* **{_p(cena)}**'
        if sm2 != '—':
            price_line += f' ({_tk(sm2)})'
        lines.append(price_line)
    if data_t != '—':
        lines.append(f'📅 *Дата торгов:* **{data_t}**')
    lines.append('')
    if market and market.get('market_mid'):
        lines.append('📈 **Рыночный анализ:**')
        low = market['market_low']
        high = market['market_high']
        lines.append(f'  🔹 Диапазон: **{_p(low)} — {_p(high)}**')
        if market.get('verdict'):
            lines.append(f'  🔥 **{market['verdict']}**')
    elif market is not None:
        lines.append('⚠️ **Рыночная оценка недоступна — проверьте вручную**')
    lines.append('')
    lines.append(f'🔗 [Перейти к лоту]({url})')
    return '\n'.join(lines)

class MaxSender:

    def __init__(self, config: dict):
        self.token = config['token']
        self.channel_id = config['channel_id']
        self.api_base = config['api_base'].rstrip('/')
        self.timeout = config['timeout']
        self.retries = config['retries']
        self.retry_delay = config['retry_delay']
        self.sent_db = config['sent_db']
        self.send_delay = config['send_delay']
        self.do_market = config.get('market_estimate', True)
        self.skip_insufficient_market = config.get('skip_insufficient_market', False)
        self.session = requests.Session()
        self.session.headers.update({'Content-Type': 'application/json', 'Authorization': self.token})

    def _post(self, endpoint: str, params: dict, payload: dict) -> Optional[dict]:
        url = f'{self.api_base}{endpoint}'
        for attempt in range(1, self.retries + 1):
            try:
                r = self.session.post(url, params=params, json=payload, timeout=self.timeout)
                if r.status_code == 200:
                    return r.json()
                logger.warning('MAX API HTTP %s попытка %d: %s', r.status_code, attempt, r.text[:300])
            except requests.RequestException as e:
                logger.warning('MAX API ошибка попытка %d/%d: %s', attempt, self.retries, e)
            if attempt < self.retries:
                time.sleep(self.retry_delay)
        return None

    def send_text(self, text: str) -> bool:
        return self._post('/messages', params={'chat_id': self.channel_id}, payload={'text': text, 'format': 'markdown'}) is not None

    def send_photo(self, photo_url: str, caption: str) -> bool:
        ok = self._post('/messages', params={'chat_id': self.channel_id}, payload={'text': caption, 'format': 'markdown', 'attachments': [{'type': 'image', 'payload': {'url': photo_url}}]}) is not None
        if not ok:
            ok = self.send_text(caption)
        return ok

    def send_lot(self, lot: dict) -> bool:
        market = lot.get('_market')
        lot_id = str(lot.get('id') or lot.get('Лот') or '')
        db_mid = 0.0
        if market is None and lot.get('market_mid') not in (None, '', '—', 'None'):
            from utils import parse_price
            db_mid = parse_price(lot.get('market_mid'))
        if market is None and db_mid > 0:
            # Рынок уже посчитан и сохранён в БД — собираем словарь из полей лота,
            # парсер/оценщик не запускаем
            from parsers.base import verdict as make_verdict
            from utils import parse_price
            lot_price = parse_price(lot.get('Цена'))
            disc_raw = lot.get('discount_pct')
            disc = parse_price(disc_raw) if disc_raw not in (None, '', '—', 'None') else None
            market = {
                'market_mid': db_mid,
                'market_low': parse_price(lot.get('market_low')) or round(db_mid * 0.85),
                'market_high': parse_price(lot.get('market_high')) or round(db_mid * 1.15),
                'verdict': make_verdict(disc, lot_price, db_mid) if disc is not None and db_mid > 0 else '',
            }
        elif market is None and self.do_market:
            try:
                from market_estimator import estimate_market_value
                from database import DB_PATH, update_lot_fields
                market = estimate_market_value(lot, db_path=DB_PATH)
                if market and market.get('ok', True):
                    # Сохраняем посчитанные поля в БД и в lot ДО расчёта хэша,
                    # иначе следующий прогон увидит расхождение с sent_lots.db
                    upd = {}
                    if market.get('market_m2'):
                        upd['cost_index'] = upd['market_m2'] = str(market['market_m2'])
                    if market.get('market_mid'):
                        upd['market_mid'] = str(market['market_mid'])
                    if market.get('market_low'):
                        upd['market_low'] = str(market['market_low'])
                    if market.get('market_high'):
                        upd['market_high'] = str(market['market_high'])
                    if market.get('discount_pct') is not None:
                        upd['discount_pct'] = str(market['discount_pct'])
                        upd['Примечание'] = (
                            f"Рынок: {market.get('market_mid', 0):,} ₽ "
                            f"({market.get('discount_pct', 0):+.1f}%)"
                        ).replace(',', ' ')
                    if market.get('analogs_count'):
                        upd['analogs_count'] = str(market['analogs_count'])
                    if market.get('sources'):
                        upd['market_sources'] = ', '.join(market['sources'])
                    if market.get('avito_algorithm_m2'):
                        upd['avito_algorithm_m2'] = str(market['avito_algorithm_m2'])
                    # FIX: Этажей/Дом тип/Дом год из аналогов НЕ пишем — они приходят
                    # из собственной карточки лота (patch_lot_dict) или НСПД/ОСМ.
                    if upd and lot_id:
                        update_lot_fields(lot_id, upd, DB_PATH)
                        lot.update(upd)
            except Exception as e:
                logger.debug('Рыночная оценка: %s', e)

        # Опционально: лоты без рыночных данных не публикуем
        if self.do_market and market and market.get('insufficient_data') and self.skip_insufficient_market:
            logger.warning('Лот %s: нет рыночных данных, отправка пропущена', lot_id)
            return False

        text = format_lot_message(lot, market)
        photo = lot.get('Фото', '—')
        logger.info('✅ photo  %s', photo)
        if photo and photo not in ('—', '', None) and str(photo).startswith('http'):
            ok = self.send_photo(photo, text)
        else:
            ok = self.send_text(text)
        if ok and lot_id:
            _upsert_sent(self.sent_db, lot_id, _lot_hash(lot))
        return ok

def send_lots_via_max(lots: list, config_path: str='', force: bool=False) -> tuple:
    config = load_config(config_path)
    sender = MaxSender(config)
    candidates = lots if force else filter_new_or_changed(lots, config['sent_db'])
    logger.info('К отправке: %d из %d лотов (force=%s)', len(candidates), len(lots), force)
    cand_ids = {str(l.get('id') or l.get('Лот') or '') for l in candidates}
    sent, sent_ids, failed_ids = (0, [], [])
    for lot in candidates:
        ok = sender.send_lot(lot)
        lot_id = str(lot.get('id') or lot.get('Лот') or '?')
        if ok:
            sent += 1
            sent_ids.append(lot_id)
            logger.info('✅ Отправлен лот %s', lot_id)
        else:
            failed_ids.append(lot_id)
            logger.error('❌ Ошибка отправки лота %s', lot_id)
        time.sleep(sender.send_delay)
    # FIX: выставляем индекс 5 (отправлено), чтобы лоты не застревали в очереди шага 5
    # и не попадали в повторную оценку/отправку.
    already_sent_ids = [str(l.get('id') or l.get('Лот') or '') for l in lots if str(l.get('id') or l.get('Лот') or '') not in cand_ids]
    to_index5 = [lid for lid in sent_ids + already_sent_ids if lid and lid != '?']
    if to_index5:
        try:
            from database import DB_PATH, update_lot_index_batch
            update_lot_index_batch(to_index5, '5', DB_PATH)
            logger.info('[ОТПРАВКА] индекс 5 выставлен для %d лотов', len(to_index5))
        except Exception as e:
            logger.warning('[ОТПРАВКА] не удалось выставить индекс 5: %s', e)
    return (len(candidates), sent)

