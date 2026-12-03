from __future__ import annotations
import logging
import re
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta
from queue import Queue
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

logger = logging.getLogger(__name__)

# Глобальная блокировка для транзакций записи
_db_write_lock = threading.RLock()

try:
    from paths import DB_PATH as _DB_PATH
    DB_PATH = str(_DB_PATH)
except ImportError:
    DB_PATH = str(Path(__file__).resolve().parent.parent / 'db_lots.db')
_TABLE_COLUMNS = [('id', 'TEXT PRIMARY KEY NOT NULL'), ('Секция', 'TEXT'), ('Тип торгов', 'TEXT'), ('Площ', 'TEXT'), ('Этаж', 'TEXT'), ('Этажей', 'TEXT'), ('Дом тип', 'TEXT'), ('Дом год', 'TEXT'), ('Дата', 'TEXT'), ('Город', 'TEXT'), ('Тип улицы', 'TEXT'), ('Улица', 'TEXT'), ('Дом', 'TEXT'), ('Квартира', 'TEXT'), ('Адрес', 'TEXT'), ('Цена', 'TEXT'), ('Sm2', 'TEXT'), ('м2кад', 'TEXT'), ('Ценакад', 'TEXT'), ('cost_index', 'TEXT'), ('market_mid', 'TEXT'), ('market_m2', 'TEXT'), ('market_low', 'TEXT'), ('market_high', 'TEXT'), ('discount_pct', 'TEXT'), ('market_sources', 'TEXT'), ('analogs_count', 'TEXT'), ('avito_algorithm_m2', 'TEXT'), ('Кадастровый', 'TEXT'), ('Собсв', 'TEXT'), ('Огранич', 'TEXT'), ('ТипИм', 'TEXT'), ('Актуальность', 'TEXT'), ('Описание', 'TEXT'), ('Примечание', 'TEXT'), ('Ссылка', 'TEXT'), ('Площадка', 'TEXT'), ('Фото', 'TEXT'), ('coord_x', 'TEXT'), ('coord_y', 'TEXT'), ('Индекс', "TEXT DEFAULT '0'"), ('Скрыт', 'INTEGER DEFAULT 0'), ('hidden_manual', 'INTEGER DEFAULT 0'), ('created_at', 'TEXT DEFAULT CURRENT_TIMESTAMP'), ('updated_at', 'TEXT'), ('market_checked_at', 'TEXT')]
_QUOTED_COLS = {'Тип торгов', 'Тип улицы', 'Дом тип', 'Дом год'}
_UPSERT_UPDATE_COLS = ['Секция', 'Тип торгов', 'Площ', 'Этаж', 'Дата', 'Город', 'Тип улицы', 'Улица', 'Дом', 'Квартира', 'Адрес', 'Цена', 'Sm2', 'Кадастровый', 'Собсв', 'Огранич', 'ТипИм', 'Актуальность', 'Описание', 'Ссылка', 'Площадка', 'Фото']

class SQLitePool:
    def __init__(self, db_path: str, max_connections: int = 5):
        self.db_path = db_path
        self.pool = Queue(maxsize=max_connections)
        
        for _ in range(max_connections):
            # check_same_thread=False для работы из разных потоков
            conn = sqlite3.connect(db_path, timeout=30, check_same_thread=False)
            conn.execute('PRAGMA journal_mode=WAL')
            conn.execute('PRAGMA synchronous=NORMAL')
            conn.execute('PRAGMA foreign_keys=ON')
            self.pool.put(conn)

    @contextmanager
    def get_connection(self):
        conn = self.pool.get()
        try:
            yield conn
        finally:
            self.pool.put(conn)

# Реестр пулов: отдельный пул соединений на каждый db_path
_pools_lock = threading.Lock()
_POOLS: Dict[str, SQLitePool] = {}


def _get_pool(db_path: str=DB_PATH) -> SQLitePool:
    key = str(Path(db_path).resolve())
    with _pools_lock:
        pool = _POOLS.get(key)
        if pool is None:
            pool = SQLitePool(key)
            _POOLS[key] = pool
        return pool

def _col_sql(name: str) -> str:
    return f'"{name}"' if name in _QUOTED_COLS else name

def init_database(db_path: str=DB_PATH) -> None:
    cols_ddl = ',\n        '.join((f'{_col_sql(n)} {t}' for n, t in _TABLE_COLUMNS))
    create_sql = f'CREATE TABLE IF NOT EXISTS lots (\n        {cols_ddl}\n    )'
    with _db_write_lock:
        with _get_pool(db_path).get_connection() as conn:
            conn.execute(create_sql)
            existing = {row[1] for row in conn.execute('PRAGMA table_info(lots)')}
            if 'Лот' in existing and 'id' in existing:
                try:
                    col_list = [row[1] for row in conn.execute('PRAGMA table_info(lots)')]
                    id_type = next((row[2] for row in conn.execute('PRAGMA table_info(lots)') if row[1] == 'id'), '')
                    if 'INT' in id_type.upper():
                        logger.info('Миграция: пересоздаём таблицу (id INTEGER -> id TEXT = Лот)')
                        conn.execute('ALTER TABLE lots RENAME TO lots_old')
                        conn.execute(create_sql)
                        new_cols_no_id = [n for n, _ in _TABLE_COLUMNS if n not in ('id', 'created_at', 'updated_at')]
                        new_cols_str = ', '.join((_col_sql(c) for c in new_cols_no_id))
                        select_parts = [_col_sql(c) if c in col_list else 'NULL' for c in new_cols_no_id]
                        conn.execute(f'INSERT INTO lots (id, {new_cols_str}) SELECT Лот, {', '.join(select_parts)} FROM lots_old')
                        conn.execute('DROP TABLE lots_old')
                        logger.info('Миграция завершена')
                        existing = {row[1] for row in conn.execute('PRAGMA table_info(lots)')}
                except Exception as e:
                    logger.warning('Ошибка миграции: %s', e)
            elif 'Лот' in existing and 'id' not in existing:
                conn.execute('ALTER TABLE lots RENAME COLUMN Лот TO id')
                logger.info('Миграция: Лот -> id')
                existing = {row[1] for row in conn.execute('PRAGMA table_info(lots)')}
            for col_name, col_type in _TABLE_COLUMNS:
                if col_name == 'id':
                    continue
                if col_name not in existing:
                    base_type = col_type.split(' ')[0]
                    conn.execute(f'ALTER TABLE lots ADD COLUMN {_col_sql(col_name)} {base_type}')
                    logger.info('Добавлен столбец: %s', col_name)
            conn.execute('DROP TRIGGER IF EXISTS trg_lots_updated')
            for idx_sql in ('CREATE INDEX IF NOT EXISTS idx_lots_index ON lots (Индекс)', 'CREATE INDEX IF NOT EXISTS idx_lots_id ON lots (id)', 'CREATE INDEX IF NOT EXISTS idx_city ON lots (Город)', 'CREATE INDEX IF NOT EXISTS idx_section ON lots (Секция)', 'CREATE INDEX IF NOT EXISTS idx_date ON lots (Дата)', 'CREATE INDEX IF NOT EXISTS idx_skryt ON lots (Скрыт)', 'CREATE INDEX IF NOT EXISTS idx_market_checked ON lots (market_checked_at)'):
                conn.execute(idx_sql)
            conn.commit()
    logger.info('БД инициализирована: %s', db_path)

def update_actuality(lot_ids: list, value: int, db_path: str=DB_PATH) -> None:
    if not lot_ids:
        return
    with _db_write_lock:
        with _get_pool(db_path).get_connection() as conn:
            placeholders = ','.join('?' * len(lot_ids))
            conn.execute(f'UPDATE lots SET Актуальность = ? WHERE id IN ({placeholders})', [value] + list(lot_ids))
            conn.commit()
    logger.debug('Актуальность=%d для %d лотов', value, len(lot_ids))

def update_actuality_not_in(lot_ids: list, value: int, db_path: str=DB_PATH) -> None:
    with _db_write_lock:
        with _get_pool(db_path).get_connection() as conn:
            if not lot_ids:
                conn.execute('UPDATE lots SET Актуальность = ?', (value,))
            else:
                placeholders = ','.join('?' * len(lot_ids))
                conn.execute(f'UPDATE lots SET Актуальность = ? WHERE id NOT IN ({placeholders})', [value] + list(lot_ids))
            conn.commit()

def get_existing_lot_ids(db_path: str=DB_PATH) -> Set[str]:
    with _get_pool(db_path).get_connection() as conn:
        rows = conn.execute('SELECT id FROM lots').fetchall()
    return {r[0] for r in rows}

def upsert_lots_batch(lots: List[Dict], db_path: str=DB_PATH) -> int:
    if not lots:
        return 0
    insert_cols = [n for n, _ in _TABLE_COLUMNS if n not in ('created_at', 'updated_at')]
    col_sql_str = ', '.join((_col_sql(c) for c in insert_cols))
    placeholders = ', '.join('?' * len(insert_cols))
    update_parts = []
    for c in _UPSERT_UPDATE_COLS:
        if c not in insert_cols:
            continue
        col = _col_sql(c)
        update_parts.append(f"{col} = CASE WHEN excluded.{col} IS NOT NULL AND TRIM(CAST(excluded.{col} AS TEXT)) NOT IN ('', '—', '-', 'None', 'null') THEN excluded.{col} ELSE lots.{col} END")
    update_parts.append("updated_at = datetime('now','localtime')")
    sql = f'INSERT INTO lots ({col_sql_str}) VALUES ({placeholders}) ON CONFLICT(id) DO UPDATE SET {', '.join(update_parts)}'
    n = 0
    with _db_write_lock:
        with _get_pool(db_path).get_connection() as conn:
            for lot in lots:
                lot_id = lot.get('id') or lot.get('Лот')
                if not lot_id:
                    continue
                vals = []
                for c in insert_cols:
                    if c == 'id':
                        vals.append(str(lot_id))
                    else:
                        vals.append(lot.get(c))
                for col, default in (('Индекс', '0'), ('Скрыт', 0), ('hidden_manual', 0)):
                    i = insert_cols.index(col)
                    if vals[i] is None:
                        vals[i] = default
                conn.execute(sql, vals)
                n += 1
            conn.commit()
    logger.debug('upsert_lots_batch: %d записей', n)
    return n

def fix_null_skryt(db_path: str=DB_PATH) -> None:
    with _db_write_lock:
        with _get_pool(db_path).get_connection() as conn:
            n = conn.execute('UPDATE lots SET Скрыт=0 WHERE Скрыт IS NULL').rowcount
            conn.commit()
    if n:
        logger.info('Исправлено Скрыт NULL->0: %d записей', n)

def _row_to_dict(row) -> dict:
    d = dict(row)
    d.setdefault('Лот', d.get('id'))
    return d

def get_lots_by_index(index_value: str, db_path: str=DB_PATH) -> List[Dict]:
    with _get_pool(db_path).get_connection() as conn:
        old_factory = conn.row_factory
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute('SELECT * FROM lots WHERE Индекс = ? AND (Скрыт = 0 OR Скрыт IS NULL) AND (hidden_manual = 0 OR hidden_manual IS NULL)', (index_value,)).fetchall()
        finally:
            conn.row_factory = old_factory
    return [_row_to_dict(r) for r in rows]

def update_lot_fields(lot_id: str, updates: Dict, db_path: str=DB_PATH) -> None:
    if not updates:
        return
    safe = {k: v for k, v in updates.items() if k not in ('id', 'Лот', 'created_at')}
    if not safe:
        return
    set_parts = [f'{_col_sql(key)} = ?' for key in safe]
    set_parts.append("updated_at = datetime('now','localtime')")
    values = list(safe.values()) + [lot_id]
    sql = f'UPDATE lots SET {', '.join(set_parts)} WHERE id = ?'
    with _db_write_lock:
        with _get_pool(db_path).get_connection() as conn:
            conn.execute(sql, values)
            conn.commit()

def update_lot_index(lot_id: str, index_value: str, db_path: str=DB_PATH) -> None:
    if not lot_id:
        return
    with _db_write_lock:
        with _get_pool(db_path).get_connection() as conn:
            conn.execute("UPDATE lots SET Индекс = ?, updated_at = datetime('now','localtime') WHERE id = ?", (index_value, lot_id))
            conn.commit()

def update_lot_index_batch(lot_ids: List[str], index_value: str, db_path: str=DB_PATH) -> int:
    ids = [lid for lid in lot_ids if lid]
    if not ids:
        return 0
    with _db_write_lock:
        with _get_pool(db_path).get_connection() as conn:
            conn.executemany("UPDATE lots SET Индекс = ?, updated_at = datetime('now','localtime') WHERE id = ?", [(index_value, lid) for lid in ids])
            conn.commit()
    return len(ids)

def get_lot_by_id(lot_id: str, db_path: str=DB_PATH) -> Optional[Dict]:
    with _get_pool(db_path).get_connection() as conn:
        old_factory = conn.row_factory
        conn.row_factory = sqlite3.Row
        try:
            row = conn.execute('SELECT * FROM lots WHERE id = ?', (lot_id,)).fetchone()
        finally:
            conn.row_factory = old_factory
    return _row_to_dict(row) if row else None

def set_lot_hidden_manual(lot_id: str, hidden: bool, db_path: str=DB_PATH) -> bool:
    val = 1 if hidden else 0
    with _db_write_lock:
        with _get_pool(db_path).get_connection() as conn:
            # FIX: статусные поля не бампают updated_at — иначе скрытие лота
            # выглядит как «изменение данных» и ломает проверки свежести/очистку.
            affected = conn.execute('UPDATE lots SET hidden_manual = ?, Скрыт = ? WHERE id = ?', (val, val, lot_id)).rowcount
            conn.commit()
    if affected:
        action = 'скрыт вручную' if hidden else 'возвращён в обработку'
        logger.info('Лот %s: %s (hidden_manual=%d)', lot_id, action, val)
    return affected > 0

def mark_market_checked(lot_ids: list, db_path: str=DB_PATH) -> None:
    """Фиксирует время последней успешной рыночной оценки лота.

    Отдельный столбец нужен потому, что updated_at бампается любым апдейтом
    (в т.ч. сменой Скрыт), и проверка «оценка свежее 24ч» по нему врёт.
    В _UPSERT_UPDATE_COLS столбца нет — upsert его не сбрасывает.
    """
    ids = [str(x) for x in (lot_ids or []) if x]
    if not ids:
        return
    with _db_write_lock:
        with _get_pool(db_path).get_connection() as conn:
            for i in range(0, len(ids), 500):
                chunk = ids[i:i + 500]
                ph = ','.join('?' * len(chunk))
                conn.execute(
                    f"UPDATE lots SET market_checked_at = datetime('now','localtime') WHERE id IN ({ph})",
                    chunk)
            conn.commit()
    logger.debug('market_checked_at обновлён для %d лотов', len(ids))

def get_hidden_manual_ids(db_path: str=DB_PATH) -> Set[str]:
    with _get_pool(db_path).get_connection() as conn:
        rows = conn.execute('SELECT id FROM lots WHERE hidden_manual = 1').fetchall()
    return {r[0] for r in rows}

def update_lot_fields_batch(updates_list: List[Tuple[str, Dict]], db_path: str=DB_PATH) -> int:
    """
    Пакетно обновляет поля для списка лотов.
    updates_list: список кортежей вида [(lot_id, {поле: значение, ...}), ...]
    """
    if not updates_list:
        return 0
        
    count = 0
    with _db_write_lock:
        with _get_pool(db_path).get_connection() as conn:
            for lot_id, updates in updates_list:
                safe = {k: v for k, v in updates.items() if k not in ('id', 'Лот', 'created_at')}
                if not safe:
                    continue
                    
                set_parts = [f"{_col_sql(key)} = ?" for key in safe]
                set_parts.append("updated_at = datetime('now','localtime')")
                values = list(safe.values()) + [lot_id]
                sql = f"UPDATE lots SET {', '.join(set_parts)} WHERE id = ?"
                
                conn.execute(sql, values)
                count += 1
            conn.commit()
            
    logger.debug('update_lot_fields_batch: %d записей обновлено', count)
    return count

def _parse_lot_date(raw: Optional[str]) -> Optional[datetime]:
    if not raw:
        return None
    s = str(raw).strip()
    if not s or s in ('—', '-', 'None', 'null'):
        return None
    m = re.search(r'(\d{2})\.(\d{2})\.(\d{4})', s)
    if m:
        try:
            return datetime(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        except ValueError:
            return None
    m = re.search(r'(\d{4})-(\d{2})-(\d{2})', s)
    if m:
        try:
            return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    return None

def cleanup_old_and_undated_lots(days: int = 60, db_path: str = DB_PATH,
                                 purge_days: Optional[int] = None,
                                 dry_run: bool = False) -> int:
    """Мягкая очистка лотов без даты / с битой датой / с датой старше `days` дней.

    Возраст лота без «Дата» считается по created_at (дата появления в БД),
    затем по updated_at — свежие лоты без даты торгов не скрываются сразу.

    По умолчанию ничего не удаляется: лот просто скрывается (Скрыт=1) и остаётся
    в БД. Скрытый лот не попадает в оценку и отправку (get_lots_by_index),
    не показывается в дашборде, но сохраняет свои поля (market_mid и др.),
    поэтому не собирается парсером заново и не уходит повторно в MAX.
    Ручные закрепления (hidden_manual=1) не трогаются.

    purge_days: если задан (> 0), лоты, скрытые очисткой более `purge_days` дней
    назад, удаляются физически. None (по умолчанию) — только скрытие.
    dry_run: только посчитать, ничего не менять в БД.
    """
    cutoff = datetime.now() - timedelta(days=days)
    purge_cutoff = datetime.now() - timedelta(days=purge_days) if purge_days and purge_days > 0 else None
    to_hide: List[str] = []
    to_purge: List[str] = []
    with _db_write_lock:
        with _get_pool(db_path).get_connection() as conn:
            rows = conn.execute('SELECT id, Дата, Скрыт, hidden_manual, updated_at, created_at FROM lots').fetchall()
            for lot_id, raw_date, skryt, manual, updated_at, created_at in rows:
                dt = _parse_lot_date(raw_date)
                if dt is None:
                    # FIX: нет даты торгов — считаем возраст по дате появления лота
                    # (created_at), а не скрываем сразу: иначе свежие лоты без
                    # «Дата» мигают и уходят в архив в день сбора.
                    dt = _parse_lot_date(created_at) or _parse_lot_date(updated_at)
                if dt is not None and dt >= cutoff:
                    continue
                if manual:
                    continue
                if purge_cutoff is not None and skryt == 1:
                    hidden_since = _parse_lot_date(updated_at)
                    if hidden_since is None or hidden_since < purge_cutoff:
                        to_purge.append(lot_id)
                        continue
                if not skryt:
                    to_hide.append(lot_id)
            if not dry_run and (to_hide or to_purge):
                if to_hide:
                    conn.executemany(
                        "UPDATE lots SET Скрыт = 1, updated_at = datetime('now','localtime') WHERE id = ?",
                        [(lid,) for lid in to_hide])
                for i in range(0, len(to_purge), 500):
                    chunk = to_purge[i:i + 500]
                    placeholders = ','.join('?' * len(chunk))
                    conn.execute(f'DELETE FROM lots WHERE id IN ({placeholders})', chunk)
                conn.commit()
    if to_hide or to_purge:
        logger.info('🧹 Очистка БД%s: скрыто %d лотов (без даты или старше %d дн.)%s',
                    ' [dry-run]' if dry_run else '', len(to_hide), days,
                    f', удалено {len(to_purge)}' if to_purge else '')
    return len(to_hide) + len(to_purge)
