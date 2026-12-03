import sqlite3
import logging
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR / 'bot_funct'))

# Исправленные "плоские" импорты
from database import get_existing_lot_ids, get_lot_by_id, update_lot_fields, update_lot_index
from market_estimator import estimate_market_value
from parsers import new_browser_context
from playwright.sync_api import sync_playwright

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)
DB_PATH = str(BASE_DIR / 'db_lots.db')

def recalc_all():
    logger.info("Начинаю пересчет всех лотов...")
    lot_ids = get_existing_lot_ids(DB_PATH)
    total = len(lot_ids)

    # Открываем браузер ОДИН раз для всех лотов
    with sync_playwright() as pw:
        browser, ctx = new_browser_context(pw)
        try:
            for i, lot_id in enumerate(lot_ids, 1):
                logger.info(f"[{i}/{total}] Пересчет лота {lot_id}...")
                lot = get_lot_by_id(lot_id, DB_PATH)
                if not lot:
                    logger.warning(f"Лот {lot_id} не найден, пропускаю.")
                    continue
                try:
                    # Передаем ctx в функцию
                    m = estimate_market_value(lot, db_path=DB_PATH, ctx=ctx)
                    if not m.get('ok', True) and m.get('error'):
                        logger.error(f"Ошибка оценки лота {lot_id}: {m.get('error')}")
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
                        upd['Примечание'] = f"Рынок: {m.get('market_mid', 0):,} ₽ ({m.get('discount_pct', 0):+.1f}%)".replace(',', ' ')
                    if m.get('analogs_count'):
                        upd['analogs_count'] = str(m['analogs_count'])
                    if m.get('sources'):
                        upd['market_sources'] = ', '.join(m['sources'])
                    if m.get('avito_algorithm_m2'):
                        upd['avito_algorithm_m2'] = str(m['avito_algorithm_m2'])
                        
                    if upd:
                        update_lot_fields(lot_id, upd, DB_PATH)
                        update_lot_index(lot_id, '4', DB_PATH)
                        logger.info(f"Лот {lot_id} успешно обновлен.")
                    else:
                        logger.info(f"Лот {lot_id}: нет данных для обновления.")
                except Exception as e:
                    logger.error(f"Критическая ошибка при пересчете лота {lot_id}: {e}")
        finally:
            ctx.close()
            browser.close()

    logger.info("Пересчет завершен.")

if __name__ == "__main__":
    recalc_all()
