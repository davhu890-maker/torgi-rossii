from __future__ import annotations
import argparse
import atexit
import configparser
import logging
import os
import re
import sqlite3
import sys
import time
import traceback
from pathlib import Path
BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR / 'bot_funct'))
from paths import CONFIG_PATH as _CONFIG, LOCK_PATH as _LOCK, LOG_PATH, RUN_FLAG_PATH as _RUN, URL_LIST_PATH, ensure_runtime_dirs
from utils import WeeklyPruningFileHandler, load_dotenv, parse_area, parse_price
ensure_runtime_dirs()
load_dotenv()

_log_cfg = configparser.ConfigParser()
_log_cfg.read(str(_CONFIG), encoding='utf-8')
_LOG_RETENTION_DAYS = _log_cfg.getint('LOGGING', 'retention_days', fallback=7)

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s | %(levelname)-7s | %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S',
    handlers=[
        logging.StreamHandler(sys.stdout),
        WeeklyPruningFileHandler(LOG_PATH, retention_days=_LOG_RETENTION_DAYS, encoding='utf-8'),
    ],
)
logger = logging.getLogger(__name__)
from database import (
    DB_PATH, cleanup_old_and_undated_lots, fix_null_skryt, get_existing_lot_ids,
    get_hidden_manual_ids, get_lots_by_index, init_database, mark_market_checked,
    update_actuality, update_actuality_not_in, update_lot_fields,
    update_lot_fields_batch, update_lot_index, update_lot_index_batch, upsert_lots_batch,
    _get_pool, _row_to_dict,
)
from inbox_handler import clear_stop_flag, process_inbox, stop_requested
from lot_filter import filter_lots, load_filter_config
from max_sender import send_lots_via_max
from nspd_fetcher import get_nspd_data
from torgi_rossii import collect_new_lots
try:
    from market_estimator import estimate_lots_batch
    HAS_MARKET = True
except ImportError:
    HAS_MARKET = False
    logger.warning('market_estimator.py не найден')
RUN_FLAG_PATH = _RUN
LOCK_PATH = _LOCK
CONFIG_PATH = str(_CONFIG)
URL_LIST = str(URL_LIST_PATH)
INBOX_WAIT_DEFAULT = 30 * 60
CADASTRE_RE = re.compile('\\d{1,2}:\\d{1,2}:\\d+:\\d+')

def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == 'win32':
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            PROCESS_QUERY_LIMITED_INFORMATION = 4096
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if not handle:
                return False
            try:
                exit_code = ctypes.c_ulong()
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return exit_code.value == 259
                return True
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True

def acquire_lock() -> bool:
    if LOCK_PATH.exists():
        try:
            old_pid = int(LOCK_PATH.read_text(encoding='utf-8').strip())
        except (ValueError, OSError):
            old_pid = 0
        if old_pid and _pid_alive(old_pid) and (old_pid != os.getpid()):
            logger.error('Уже запущен другой экземпляр (pid=%s, lock=%s). Выход.', old_pid, LOCK_PATH)
            return False
        try:
            LOCK_PATH.unlink()
        except OSError:
            pass
    LOCK_PATH.write_text(str(os.getpid()), encoding='utf-8')
    atexit.register(release_lock)
    return True

def release_lock() -> None:
    try:
        if LOCK_PATH.exists():
            content = LOCK_PATH.read_text(encoding='utf-8').strip()
            if content == str(os.getpid()):
                LOCK_PATH.unlink()
    except OSError:
        pass

def clear_run_flag() -> None:
    if RUN_FLAG_PATH.exists():
        try:
            RUN_FLAG_PATH.unlink()
        except OSError:
            pass

def run_requested() -> bool:
    return RUN_FLAG_PATH.exists()

def _load_base_urls(path: str) -> list:
    p = Path(path)
    if not p.exists():
        return []
    return [line.strip() for line in p.read_text(encoding='utf-8').splitlines() if line.strip() and (not line.strip().startswith('#'))]

def _load_steps(path: str) -> dict:
    c = configparser.ConfigParser()
    c.read(path, encoding='utf-8')

    def b(key: str, default: bool=True) -> bool:
        if c.has_option('STEPS', key):
            return c.getboolean('STEPS', key)
        return default
    return {'step1_collect': b('step1_enabled', True), 'step2_nspd': b('step2_nspd_enabled', True), 'step3_filter': b('step3_filter_enabled', True), 'step4_market': b('step4_market_enabled', True), 'step5_send': b('step5_enabled', True)}

def get_all_ready_lots(db: str) -> list:
    seen, res = (set(), [])
    for idx in ('3', '2', '1'):
        for lot in get_lots_by_index(idx, db):
            lid = lot.get('Лот')
            if lid and lid not in seen:
                seen.add(lid)
                res.append(lot)
    return res

def bulk_update_index(lots: list, idx: str, db: str) -> int:
    ids = [lot.get('Лот') or lot.get('id') for lot in lots]
    return update_lot_index_batch(ids, idx, db)

def get_market_candidates(db: str, stale_hours: int = 24) -> list:
    """Шаг 4: все лоты индекса 3 + лоты индексов 4/5, оценённые более stale_hours назад.

    Индекс 4 — очередь на отправку, 5 — уже отправленные. Обе группы должны
    переоцениваться, если оценка устарела, иначе лот на 4/5 выпадает из
    ре-фильтрации и оценки навсегда.
    Свежесть считается по market_checked_at, а не по updated_at: updated_at
    бампается любым апдейтом (в т.ч. сменой Скрыт/Индекса).
    """
    result = get_lots_by_index('3', db)
    seen = {str(l.get('id') or l.get('Лот')) for l in result}
    with _get_pool(db).get_connection() as conn:
        old_factory = conn.row_factory
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                """
                SELECT * FROM lots
                WHERE Индекс IN ('4', '5')
                  AND (Скрыт = 0 OR Скрыт IS NULL)
                  AND (hidden_manual = 0 OR hidden_manual IS NULL)
                  AND (market_checked_at IS NULL
                       OR datetime(market_checked_at) < datetime('now','localtime', ?))
                """,
                (f'-{int(stale_hours)} hours',),
            ).fetchall()
        finally:
            conn.row_factory = old_factory
    added = 0
    for r in rows:
        d = _row_to_dict(r)
        lid = str(d.get('id') or d.get('Лот'))
        if lid not in seen:
            seen.add(lid)
            result.append(d)
            added += 1
    logger.info('[ШАГ 4] кандидатов: %d (индекс 3: %d, повторная оценка: %d)', len(result), len(result) - added, added)
    return result

def _finalize_market_step(lots: list, db: str) -> None:
    """Фиксирует market_checked_at и разводит лоты по очередям после оценки."""
    ids = [str(l.get('Лот') or l.get('id')) for l in lots if l.get('Лот') or l.get('id')]
    if not ids:
        return
    mark_market_checked(ids, db)
    unchanged_sent: list = []
    try:
        from max_sender import filter_new_or_changed, load_config as _load_sender_config
        sent_db = _load_sender_config(CONFIG_PATH)['sent_db']
        changed = {str(l.get('Лот') or l.get('id')) for l in filter_new_or_changed(lots, sent_db)}
        unchanged_sent = [i for i in ids if i not in changed]
    except Exception as e:
        logger.warning('[МАРКЕТ] сверка с sent_lots.db не удалась: %s', e)
    if unchanged_sent:
        update_lot_index_batch(unchanged_sent, '5', db)
        logger.info('[МАРКЕТ] уже отправлены без изменений → индекс 5: %d', len(unchanged_sent))

def process_lots_nspd(lots: list, db: str) -> int:
    processed = 0
    skip = ('ДОЛЯ', 'ЛОТ')
    logger.info('%-12s | %-25s | %-15s | Детали', 'Лот ID', 'Кадастровый', 'Статус')
    logger.info('-' * 90)
    for lot in lots:
        if stop_requested():
            logger.info('[НСПД] остановка по /stop')
            break
        lid = str(lot.get('Лот', '?'))
        vid = lot.get('Вид', '')
        cad = lot.get('Кадастровый', '—')
        if vid in skip:
            logger.info('%-12s | %-25s | %-15s | Вид: %s', lid, cad, '[ПРОПУСК]', vid)
            update_lot_index(lid, '2', db)
            continue
        if not cad or cad == '—' or (not CADASTRE_RE.match(str(cad))):
            logger.info('%-12s | %-25s | %-15s', lid, cad, '[НЕТ_КАДАСТРА]')
            update_lot_index(lid, '2', db)
            continue
        current_tip_im = lot.get('ТипИм')
        current_area = parse_area(lot.get('Площ'))
        
        data = get_nspd_data(cad, current_tip_im=current_tip_im)
        if not data:
            logger.warning('%-12s | %-25s | %-15s', lid, cad, '[НЕТ_ДАННЫХ]')
            update_lot_index(lid, '2', db)
            continue
            
        updates = {k: v for k, v in data.items() if not k.startswith('_') and v not in (None, '—')}
        
        # ЗАЩИТА ПЛОЩАДИ: Если разница > 20%, оставляем исходную площадь
        if 'Площ' in updates:
            nspd_area = parse_area(updates['Площ'])
            if current_area > 0 and nspd_area > 0:
                if abs(current_area - nspd_area) / current_area > 0.2:
                    logger.info('НСПД площадь (%.1f) сильно отличается от исходной (%.1f), оставляем исходную', nspd_area, current_area)
                    updates.pop('Площ')

        p = parse_price(lot.get('Цена'))
        # Используем актуальную итоговую площадь для вычисления цены за квадрат
        final_area = parse_area(updates.get('Площ', lot.get('Площ')))
        if p > 0 and final_area > 0:
            updates['Sm2'] = str(round(p / final_area / 1000, 1))
            
        update_lot_fields(lid, updates, db)
        update_lot_index(lid, '2', db)
        processed += 1
        logger.info('%-12s | %-25s | %-15s | Пл:%s Эт:%s', lid, cad, '[УСПЕШНО]', updates.get('Площ', lot.get('Площ', '—')), data.get('Этаж', '—'))
        time.sleep(0.5)
    return processed

def process_lots_market(lots: list, db: str) -> int:
    if not HAS_MARKET or not lots:
        return 0

    import datetime
    now = datetime.datetime.now()
    lots_to_estimate = []
    skipped_fresh: list = []
    
    # Фильтруем лоты, оставляя только те, у которых рынок оценён менее 24 часов назад
    for lot in lots:
        checked_at = lot.get('market_checked_at')
        market_mid = lot.get('market_mid')
        skip = False
        
        if market_mid and market_mid not in ('—', 'None', '') and checked_at:
            try:
                checked_time = datetime.datetime.strptime(str(checked_at), '%Y-%m-%d %H:%M:%S')
                if (now - checked_time).total_seconds() < 86400:  # 24 часа в секундах
                    skip = True
            except Exception:
                pass
                
        if skip:
            lid = lot.get('Лот') or lot.get('id')
            logger.info('Пропуск лота %s: оценка обновлялась менее 24ч назад', lid)
            update_lot_index(str(lid), '4', db)
            skipped_fresh.append(lot)
        else:
            lots_to_estimate.append(lot)

    if not lots_to_estimate:
        logger.info('[МАРКЕТ] Нет лотов, требующих свежей оценки.')
        _finalize_market_step(skipped_fresh, db)
        return 0

    logger.info('%-12s | %-16s | %-8s | %-7s | Источники', 'Лот ID', 'Рыночная цена', 'Скидка', 'Аналоги')
    logger.info('-' * 90)
    try:
        results = estimate_lots_batch(lots_to_estimate, db_path=db)
    except Exception as e:
        logger.error('[МАРКЕТ] batch failed: %s', e, exc_info=True)
        return 0

    processed = 0
    processed_ok: list = []
    # ВАЖНО: В цикле ниже используем отфильтрованный список lots_to_estimate
    for lot, m in zip(lots_to_estimate, results):
        lid = str(lot.get('Лот') or lot.get('id') or '?')
        if not m.get('ok', True) and m.get('error'):
            logger.error('[МАРКЕТ] %s: %s (индекс не меняется)', lid, m.get('error'))
            continue
        upd = {}
        if m.get('market_m2'):
            upd['cost_index'] = upd['market_m2'] = str(m['market_m2'])
        if m.get('market_mid'):
            upd['market_mid'] = str(m['market_mid'])
        if m.get('market_low'):
            upd['market_low'] = str(m['market_low'])
        if m.get('market_high'):
            upd['market_high'] = str(m['market_high'])
        if m.get('discount_pct') is not None:
            upd['discount_pct'] = str(m['discount_pct'])
            upd['Примечание'] = f'Рынок: {m.get('market_mid', 0):,} ₽ ({m.get('discount_pct', 0):+.1f}%)'.replace(',', ' ')
        if m.get('analogs_count'):
            upd['analogs_count'] = str(m['analogs_count'])
        if m.get('sources'):
            upd['market_sources'] = ', '.join(m['sources'])
        if m.get('avito_algorithm_m2'):
            upd['avito_algorithm_m2'] = str(m['avito_algorithm_m2'])
        # FIX: Этажей/Дом тип/Дом год НЕ переносим из аналогов — они заполняются
        # из собственной карточки лота (patch_lot_dict) или НСПД/ОСМ.
        if upd:
            update_lot_fields(lid, upd, db)
            lot.update(upd)
        lot['_market'] = m
        update_lot_index(lid, '4', db)
        processed += 1
        processed_ok.append(lot)
        price_formatted = f'{m.get('market_mid') or 0:,}'.replace(',', ' ') + ' ₽'
        discount = f'{m.get('discount_pct'):+.1f}%' if m.get('discount_pct') is not None else '—'
        sources = ', '.join(m.get('sources') or []) or 'нет'
        logger.info('%-12s | %-16s | %-8s | %-7s | %s', lid, price_formatted, discount, str(m.get('analogs_count') or 0), sources)
    _finalize_market_step(processed_ok + skipped_fresh, db)
    return processed

def _do_send(lots: list, label: str='', force: bool=False) -> None:
    if not lots:
        logger.info('[ОТПРАВКА] Нет лотов | %s', label)
        return
    logger.info('[ОТПРАВКА] %s | %d лотов (force=%s)', label, len(lots), force)
    try:
        checked, sent = send_lots_via_max(lots, CONFIG_PATH, force=force)
        if sent:
            logger.info('[ОТПРАВКА] %s отправлено (проверено:%s)', sent, checked)
        else:
            logger.info('[ОТПРАВКА] новых нет (проверено:%s)', checked)
    except ValueError as e:
        logger.warning('[ОТПРАВКА] пропущено: %s', e)
    except Exception as e:
        logger.error('[ОТПРАВКА] сбой: %s', e)

def check_inbox(db: str, cfg: str, wait: int=0, poll: int=1) -> list:
    try:
        return process_inbox(db_path=db, config_path=cfg, send_replies=True, wait_sec=wait, poll_sec=poll)
    except Exception as e:
        logger.warning('[INBOX] ошибка: %s', e)
        return []

def _maybe_inbox(args, db: str, cfg: str, collector: list, wait: int=0) -> bool:
    if args.no_inbox:
        return not stop_requested()
    cmds = check_inbox(db, cfg, wait=wait, poll=1 if wait == 0 else 10)
    if cmds:
        collector.extend(cmds)
    if stop_requested():
        return False
    return True

def run_pipeline(args, steps: dict, commands_collector: list | None=None) -> bool:
    if commands_collector is None:
        commands_collector = []
    if steps['step1_collect']:
        logger.info('[ШАГ 1] Сбор...')
        try:
            urls = _load_base_urls(URL_LIST)
            existing_ids = {str(x) for x in get_existing_lot_ids(DB_PATH)}
            collected, seen_ids = ([], set())
            if urls:
                collected, seen_ids = collect_new_lots(base_urls=urls, existing_lot_ids=existing_ids, config_path=CONFIG_PATH)
            collected = collected or []
            seen_ids = {str(x) for x in (seen_ids or ())}
            fresh_ids = [str(lot.get('Лот')) for lot in collected if lot.get('Лот') and str(lot.get('Лот')) not in existing_ids]
            if collected:
                logger.info('[ШАГ 1] получено с сайта: %d (новых: %d)', len(collected), len(fresh_ids))
                # upsert обновляет Цена/Дата/Sm2 у существующих лотов (полный скан),
                # но Индекс у них не трогает — стадия сохраняется.
                upsert_lots_batch(collected, DB_PATH)
            else:
                logger.info('[ШАГ 1] новых нет')
            if fresh_ids:
                update_lot_index_batch(fresh_ids, '1', DB_PATH)
            if seen_ids:
                # всё, что видели на сайте — актуально
                update_actuality(list(seen_ids), 1, DB_PATH)
                # всё, чего не видели — снято с торгов
                update_actuality_not_in(list(seen_ids), 0, DB_PATH)
                logger.info('[ШАГ 1] Актуальность: активно=%d, снято=%d', len(seen_ids), len(existing_ids - seen_ids))
        except Exception as e:
            logger.error('[ШАГ 1] ошибка: %s', e)
    else:
        logger.info('[ШАГ 1] пропущен')
    if stop_requested():
        return False
    if not _maybe_inbox(args, DB_PATH, CONFIG_PATH, commands_collector):
        return False
    if steps['step2_nspd']:
        logger.info('[ШАГ 2] НСПД...')
        lots = get_lots_by_index('1', DB_PATH)
        if lots:
            logger.info('[ШАГ 2] обработано: %d', process_lots_nspd(lots, DB_PATH))
        else:
            logger.info('[ШАГ 2] нет лотов')
    else:
        lots = get_lots_by_index('1', DB_PATH)
        if lots:
            n = bulk_update_index(lots, '2', DB_PATH)
            logger.info('[ШАГ 2] пропущен, переведено: %d', n)
        else:
            logger.info('[ШАГ 2] пропущен')
    if not _maybe_inbox(args, DB_PATH, CONFIG_PATH, commands_collector):
        return False
    if steps['step3_filter']:
        logger.info('[ШАГ 3] Фильтр...')
        try:
            cfg = load_filter_config(CONFIG_PATH)
            all_l = get_all_ready_lots(DB_PATH)
            if all_l:
                filtered = filter_lots(all_l, cfg)
                logger.info('[ШАГ 3] всего:%d после:%d', len(all_l), len(filtered))
                manual_hidden = get_hidden_manual_ids(DB_PATH)
                fid = {lot.get('Лот') for lot in filtered if lot.get('Лот')}
                hide_items = []
                for lot in all_l:
                    lid = lot.get('Лот')
                    if not lid or lid in manual_hidden:
                        continue
                    hide_items.append((lid, {'Скрыт': 1 if lid not in fid else 0}))
                update_lot_fields_batch(hide_items, DB_PATH)
                filtered_active = [l for l in filtered if l.get('Лот') not in manual_hidden]
                if len(filtered_active) < len(filtered):
                    logger.info('[ШАГ 3] пропущено ручных: %d', len(filtered) - len(filtered_active))
                bulk_update_index(filtered_active, '3', DB_PATH)
            else:
                logger.info('[ШАГ 3] нет лотов')
        except Exception as e:
            logger.error('[ШАГ 3] ошибка: %s', e)
    else:
        lots = get_lots_by_index('2', DB_PATH)
        if lots:
            n = bulk_update_index(lots, '3', DB_PATH)
            logger.info('[ШАГ 3] пропущен, переведено: %d', n)
        else:
            logger.info('[ШАГ 3] пропущен')
    if not _maybe_inbox(args, DB_PATH, CONFIG_PATH, commands_collector):
        return False
    if steps['step4_market'] and (not args.no_market):
        logger.info('[ШАГ 4] Оценка...')
        lots = get_market_candidates(DB_PATH, stale_hours=24)
        if lots:
            logger.info('[ШАГ 4] оценено: %d', process_lots_market(lots, DB_PATH))
        else:
            logger.info('[ШАГ 4] нет лотов')
    else:
        lots = get_lots_by_index('3', DB_PATH)
        if lots:
            n = bulk_update_index(lots, '4', DB_PATH)
            logger.info('[ШАГ 4] пропущен, переведено: %d', n)
        else:
            logger.info('[ШАГ 4] пропущен')
    if not _maybe_inbox(args, DB_PATH, CONFIG_PATH, commands_collector):
        return False
    if steps['step5_send'] and (not args.no_send):
        logger.info('[ШАГ 5] Отправка...')
        ready = get_lots_by_index('4', DB_PATH)
        if ready:
            _do_send(ready, 'основной', force=args.force_send)
        else:
            logger.info('[ШАГ 5] нет готовых')
    else:
        logger.info('[ШАГ 5] пропущен')
    logger.info('ЗАВЕРШЕНО')
    return True

def main() -> None:
    ap = argparse.ArgumentParser(description='Torgi-Rossii bot pipeline')
    ap.add_argument('--no-send', action='store_true', help='Не отправлять в MAX')
    ap.add_argument('--send-only', action='store_true', help='Только отправка индекса 4')
    ap.add_argument('--force-send', action='store_true', help='Принудительная отправка (игнорировать sent_lots.db)')
    ap.add_argument('--no-market', action='store_true', help='Пропустить оценку рынка')
    ap.add_argument('--no-inbox', action='store_true', help='Без обработки inbox')
    ap.add_argument('--once', action='store_true', help='Один прогон без ожидания /run после пайплайна')
    ap.add_argument('--inbox-wait', type=int, default=INBOX_WAIT_DEFAULT, help='Секунды ожидания команд после пайплайна (default 1800)')
    args = ap.parse_args()
    if not acquire_lock():
        sys.exit(2)
    try:
        init_database(DB_PATH)
        fix_null_skryt(DB_PATH)
        cleanup_old_and_undated_lots(days=60, db_path=DB_PATH)
        clear_stop_flag()
        clear_run_flag()
        if args.send_only:
            logger.info('[SEND-ONLY]')
            ready = get_lots_by_index('4', DB_PATH)
            if ready:
                _do_send(ready, 'send-only', force=args.force_send)
            else:
                logger.info('[SEND-ONLY] нет лотов')
            return
        cycle = 0
        while True:
            cycle += 1
            clear_stop_flag()
            all_commands: list = []
            if not args.no_inbox:
                logger.info('INBOX: быстрая проверка перед циклом %d', cycle)
                cmds = check_inbox(DB_PATH, CONFIG_PATH, wait=0, poll=1)
                if cmds:
                    all_commands.extend(cmds)
                    logger.info('INBOX: команды: %s', cmds)
                if stop_requested():
                    logger.info('Получен /stop — выход.')
                    break
            steps = _load_steps(CONFIG_PATH)
            logger.info('=' * 80)
            logger.info('СТАРТ цикл=%d steps=%s', cycle, steps)
            logger.info('=' * 80)
            run_pipeline(args, steps, commands_collector=all_commands)
            clear_run_flag()
            if args.no_inbox or args.once or args.send_only:
                break
            if stop_requested():
                logger.info('Получен /stop после пайплайна — выход.')
                break
            logger.info('INBOX: ожидание команд до %d мин ( /run — новый цикл, /stop — выход )', args.inbox_wait // 60)
            cmds = check_inbox(DB_PATH, CONFIG_PATH, wait=args.inbox_wait, poll=10)
            if cmds:
                all_commands.extend(cmds)
                logger.info('INBOX: после ожидания: %s', cmds)
            if stop_requested():
                logger.info('Получен /stop — выход.')
                break
            if run_requested() or '/run' in cmds:
                logger.info('Получен /run — новый цикл.')
                clear_run_flag()
                continue
            logger.info('INBOX: окно ожидания завершено без /run — выход.')
            break
        logger.info('Работа завершена.')
        sys.exit(0)
    except Exception as e:
        logger.critical('СБОЙ: %s\n%s', e, traceback.format_exc())
        sys.exit(1)
    finally:
        release_lock()
if __name__ == '__main__':
    main()