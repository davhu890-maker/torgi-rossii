import argparse
import json
import math
import os
import re
import sqlite3
from pathlib import Path
from flask import Flask, jsonify, request, send_from_directory
STATIC_DIR = Path(__file__).resolve().parent
_PROJECT_ROOT = STATIC_DIR.parent
try:
    sys_path_bot = str(_PROJECT_ROOT / 'bot_funct')
    if sys_path_bot not in __import__('sys').path:
        __import__('sys').path.insert(0, sys_path_bot)
    from paths import DB_PATH as _DB
    DEFAULT_DB = str(_DB)
except Exception:
    DEFAULT_DB = str(_PROJECT_ROOT / 'db_lots.db')
app = Flask(__name__, static_folder=str(STATIC_DIR))
DB_PATH = DEFAULT_DB

def _connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def _to_float(val, default=None):
    if val is None or str(val).strip() in ('', '—', 'None', 'null'):
        return default
    try:
        return float(str(val).replace(' ', '').replace(',', '.').replace('\xa0', ''))
    except (ValueError, TypeError):
        return default

def _parse_date_sort(raw: str) -> str:
    if not raw:
        return '9999-99-99'
    m = re.match('(\\d{2})\\.(\\d{2})\\.(\\d{4})', str(raw))
    if m:
        return f'{m.group(3)}-{m.group(2)}-{m.group(1)}'
    return str(raw)

def _epsg3857_to_wgs84(x, y):
    try:
        lon = float(x) / 20037508.34 * 180.0
        lat = math.degrees(2 * math.atan(math.exp(float(y) / 20037508.34 * math.pi)) - math.pi / 2)
        return (round(lat, 6), round(lon, 6))
    except Exception:
        return (None, None)

def _enrich(row: dict) -> dict:
    d = dict(row)
    d['_цена'] = _to_float(d.get('Цена'))
    d['_площадь'] = _to_float(d.get('Площ'))
    d['_рынок'] = _to_float(d.get('market_mid'))
    d['_рынок_м2'] = _to_float(d.get('market_m2'))
    d['_скидка'] = _to_float(d.get('discount_pct'))
    d['_sm2'] = _to_float(d.get('Sm2'))
    d['_ценакад'] = _to_float(d.get('Ценакад'))
    d['_дата_сорт'] = _parse_date_sort(d.get('Дата'))
    if d['_рынок'] and d['_цена']:
        d['_прибыль'] = round(d['_рынок'] - d['_цена'])
    else:
        d['_прибыль'] = None
    cx, cy = (d.get('coord_x'), d.get('coord_y'))
    if cx and cy and (str(cx) not in ('—', '', 'None')):
        try:
            xf, yf = (float(cx), float(cy))
            if abs(xf) > 180 or abs(yf) > 90:
                lat, lon = _epsg3857_to_wgs84(xf, yf)
            else:
                lat, lon = (round(yf, 6), round(xf, 6))
            d['_lat'] = lat
            d['_lon'] = lon
        except Exception:
            d['_lat'] = d['_lon'] = None
    else:
        d['_lat'] = d['_lon'] = None
    return d

def _load_lots(filters: dict=None) -> list:
    filters = filters or {}
    where_clauses = ['(Скрыт = 0 OR Скрыт IS NULL)']
    params = []
    q = filters.get('q', '').strip()
    if q:
        where_clauses.append('(Адрес LIKE ? OR id LIKE ? OR Улица LIKE ? OR Кадастровый LIKE ?)')
        like = f'%{q}%'
        params += [like, like, like, like]
    if filters.get('section'):
        where_clauses.append('Секция = ?')
        params.append(filters['section'])
    if filters.get('trade_type'):
        where_clauses.append('"Тип торгов" LIKE ?')
        params.append(f'%{filters['trade_type']}%')
    if filters.get('tip_im'):
        where_clauses.append('ТипИм LIKE ?')
        params.append(f'%{filters['tip_im']}%')
    if filters.get('index_val'):
        where_clauses.append('Индекс = ?')
        params.append(filters['index_val'])
    if filters.get('has_market'):
        where_clauses.append("market_mid IS NOT NULL AND market_mid != '' AND market_mid != '—'")
    if filters.get('actual') == '1':
        pass
    sql = 'SELECT * FROM lots'
    if where_clauses:
        sql += ' WHERE ' + ' AND '.join(where_clauses)
    sql += ' ORDER BY created_at DESC'
    try:
        with _connect() as conn:
            existing_cols = {r[1] for r in conn.execute('PRAGMA table_info(lots)')}
            actual_filter = filters.get('actual') == '1' and 'Актуальность' in existing_cols
            if actual_filter:
                new_where = ' AND '.join(where_clauses) if where_clauses else ''
                if new_where:
                    new_where += ' AND Актуальность = 1'
                else:
                    new_where = 'Актуальность = 1'
                sql = f'SELECT * FROM lots WHERE {new_where} ORDER BY created_at DESC'
            else:
                sql = 'SELECT * FROM lots'
                if where_clauses:
                    sql += ' WHERE ' + ' AND '.join(where_clauses)
                sql += ' ORDER BY created_at DESC'
            rows = conn.execute(sql, params).fetchall()
    except sqlite3.Error as e:
        return []
    lots = []
    for row in rows:
        d = _enrich(dict(row))
        for col in ('market_mid', 'market_m2', 'discount_pct'):
            if col not in existing_cols:
                d[col] = None
                d[f'_{col.replace('market_', 'рынок_').replace('discount_pct', 'скидка')}'] = None
        if d['_скидка'] is None and d['_рынок'] and d['_цена']:
            d['_скидка'] = round((d['_рынок'] - d['_цена']) / d['_рынок'] * 100, 2)
        lots.append(d)

    def _in_range(val, lo, hi):
        if val is None:
            return True
        if lo is not None and val < lo:
            return False
        if hi is not None and val > hi:
            return False
        return True
    price_lo = _to_float(filters.get('price_lo'))
    price_hi = _to_float(filters.get('price_hi'))
    disc_lo = _to_float(filters.get('disc_lo'))
    disc_hi = _to_float(filters.get('disc_hi'))
    area_lo = _to_float(filters.get('area_lo'))
    area_hi = _to_float(filters.get('area_hi'))
    date_from = filters.get('date_from', '')
    date_to = filters.get('date_to', '')
    profit_lo = _to_float(filters.get('profit_lo'))
    filtered = []
    for lot in lots:
        if not _in_range(lot['_цена'], price_lo, price_hi):
            continue
        if not _in_range(lot['_скидка'], disc_lo, disc_hi):
            continue
        if not _in_range(lot['_площадь'], area_lo, area_hi):
            continue
        if profit_lo is not None:
            if lot['_прибыль'] is None or lot['_прибыль'] < profit_lo:
                continue
        if date_from:
            if lot['_дата_сорт'] < date_from:
                continue
        if date_to:
            if lot['_дата_сорт'] > date_to:
                continue
        filtered.append(lot)
    return filtered

@app.route('/')
def index():
    return send_from_directory(str(STATIC_DIR), 'dashboard.html')

@app.route('/api/lots')
def api_lots():
    filters = {k: v for k, v in request.args.items() if v}
    lots = _load_lots(filters)
    sort_by = request.args.get('sort', 'created_at')
    sort_map = {
        'price_asc': (lambda l: l['_цена'] or 0, False),
        'price_desc': (lambda l: l['_цена'] or 0, True),
        'disc_asc': (lambda l: l['_скидка'] if l['_скидка'] is not None else 999, False),
        'disc_desc': (lambda l: l['_скидка'] if l['_скидка'] is not None else -999, True),
        'profit_desc': (lambda l: l['_прибыль'] or 0, True),
        'date_asc': (lambda l: l['_дата_сорт'], False),
        'date_desc': (lambda l: l['_дата_сорт'], True),
        'area_asc': (lambda l: l['_площадь'] or 0, False),
        'area_desc': (lambda l: l['_площадь'] or 0, True)
    }
    if sort_by in sort_map:
        key_func, is_reverse = sort_map[sort_by]
        lots.sort(key=key_func, reverse=is_reverse)
    page = max(1, int(request.args.get('page', 1)))
    per_page = min(100, int(request.args.get('per_page', 20)))
    total = len(lots)
    start = (page - 1) * per_page
    page_lots = lots[start:start + per_page]
    return jsonify({'total': total, 'page': page, 'per_page': per_page, 'pages': math.ceil(total / per_page) if total else 1, 'lots': page_lots})

@app.route('/api/stats')
def api_stats():
    filters = {k: v for k, v in request.args.items() if v and k != 'sort'}
    lots = _load_lots(filters)
    total = len(lots)
    with_market = [l for l in lots if l['_рынок']]
    with_price = [l for l in lots if l['_цена']]

    def _avg(lst, key):
        vals = [l[key] for l in lst if l[key] is not None]
        return round(sum(vals) / len(vals)) if vals else None

    def _med(lst, key):
        vals = sorted((l[key] for l in lst if l[key] is not None))
        n = len(vals)
        if not n:
            return None
        return vals[n // 2]
    top_discount = sorted([l for l in with_market if l['_скидка'] is not None], key=lambda l: -(l['_скидка'] or 0))[:5]
    top_profit = sorted([l for l in lots if l['_прибыль']], key=lambda l: -(l['_прибыль'] or 0))[:5]
    from collections import Counter
    sections = Counter((l.get('Секция') or '—' for l in lots))
    trade_types = Counter((l.get('Тип торгов') or '—' for l in lots))
    indexes = Counter((str(l.get('Индекс') or '0') for l in lots))
    prices = sorted((l['_цена'] for l in with_price))
    price_hist = []
    if prices:
        lo, hi = (prices[0], prices[-1])
        if lo < hi:
            step = (hi - lo) / 10
            buckets = [0] * 10
            for p in prices:
                idx = min(int((p - lo) / step), 9)
                buckets[idx] += 1
            price_hist = [{'label': f'{(lo + i * step) / 1000000.0:.1f}М', 'count': buckets[i]} for i in range(10)]
    scatter = [{'id': l.get('id') or l.get('Лот'), 'x': l['_цена'], 'y': l['_скидка'], 'area': l['_площадь'], 'addr': (l.get('Адрес') or l.get('Улица') or '')[:40], 'market': l['_рынок']} for l in with_market if l['_цена'] and l['_скидка'] is not None]
    return jsonify({'total': total, 'with_market': len(with_market), 'avg_price': _avg(with_price, '_цена'), 'med_price': _med(with_price, '_цена'), 'avg_discount': _avg(with_market, '_скидка'), 'total_profit': sum((l['_прибыль'] or 0 for l in lots)), 'top_discount': [_slim(l) for l in top_discount], 'top_profit': [_slim(l) for l in top_profit], 'sections': dict(sections.most_common(10)), 'trade_types': dict(trade_types.most_common(10)), 'indexes': dict(indexes), 'price_hist': price_hist, 'scatter': scatter[:200]})

@app.route('/api/meta')
def api_meta():
    try:
        with _connect() as conn:
            sections = [r[0] for r in conn.execute("SELECT DISTINCT Секция FROM lots WHERE Секция IS NOT NULL AND Секция != '' ORDER BY Секция")]
            trade_types = [r[0] for r in conn.execute('SELECT DISTINCT "Тип торгов" FROM lots WHERE "Тип торгов" IS NOT NULL ORDER BY "Тип торгов"')]
            tip_ims = [r[0] for r in conn.execute("SELECT DISTINCT ТипИм FROM lots WHERE ТипИм IS NOT NULL AND ТипИм != '' AND ТипИм != '—' ORDER BY ТипИм")]
            price_range = conn.execute("SELECT MIN(CAST(Цена AS REAL)), MAX(CAST(Цена AS REAL)) FROM lots WHERE Цена NOT IN ('—','',NULL)").fetchone()
            total = conn.execute('SELECT COUNT(*) FROM lots').fetchone()[0]
            existing_cols = {r[1] for r in conn.execute('PRAGMA table_info(lots)')}
    except sqlite3.Error:
        return (jsonify({'error': 'DB unavailable'}), 500)
    return jsonify({'sections': sections, 'trade_types': trade_types, 'tip_ims': tip_ims, 'price_min': price_range[0], 'price_max': price_range[1], 'total': total, 'has_market_cols': 'market_mid' in existing_cols, 'has_actual_col': 'Актуальность' in existing_cols, 'db_path': DB_PATH})

@app.route('/api/lot/<lot_id>')
def api_lot(lot_id):
    try:
        with _connect() as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute('SELECT * FROM lots WHERE id = ?', (lot_id,)).fetchone()
    except sqlite3.Error:
        return (jsonify({'error': 'DB error'}), 500)
    if not row:
        return (jsonify({'error': 'not found'}), 404)
    return jsonify(_enrich(dict(row)))

@app.route('/api/lot/<lot_id>/hide', methods=['POST'])
def api_hide_lot(lot_id):
    try:
        from database import set_lot_hidden_manual
        # Вызываем функцию скрытия из базы данных бота
        success = set_lot_hidden_manual(lot_id, hidden=True, db_path=DB_PATH)
        if success:
            return jsonify({"status": "ok", "message": f"Лот {lot_id} скрыт"})
        else:
            return jsonify({"error": "Лот не найден"}), 404
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route('/api/lot/<lot_id>/recalc', methods=['POST'])
def api_recalc_lot(lot_id):
    try:
        from database import get_lot_by_id, update_lot_fields, update_lot_index
        from market_estimator import estimate_market_value
        from nspd_fetcher import get_nspd_data  # Импортируем модуль кадастра
        
        # 1. Получаем лот из БД
        lot = get_lot_by_id(lot_id, DB_PATH)
        if not lot:
            return jsonify({"error": "Лот не найден"}), 404
            
        # 2. НОВОЕ: Обновляем данные об объекте (кадастр/НСПД)
        cadastral = lot.get('Кадастровый')
        if cadastral and cadastral not in ('—', ''):
            nspd_data = get_nspd_data(cadastral, current_tip_im=lot.get('ТипИм'))
            if nspd_data:
                nspd_updates = {k: v for k, v in nspd_data.items() if not k.startswith('_') and v not in (None, '—')}
                
                # ЗАЩИТА ПЛОЩАДИ ПРИ РУЧНОМ ПЕРЕСЧЕТЕ
                from utils import parse_area
                current_area = parse_area(lot.get('Площ'))
                if 'Площ' in nspd_updates:
                    nspd_area = parse_area(nspd_updates['Площ'])
                    if current_area > 0 and nspd_area > 0 and abs(current_area - nspd_area) / current_area > 0.2:
                        nspd_updates.pop('Площ')

                if nspd_updates:
                    update_lot_fields(lot_id, nspd_updates, DB_PATH)
                    lot.update(nspd_updates)  # Обновляем локальный словарь перед оценкой рынка
            
        # 3. Запускаем модуль рыночной оценки
        m = estimate_market_value(lot, db_path=DB_PATH)
        
        if not m.get('ok', True) and m.get('error'):
            return jsonify({"error": m.get('error')}), 500
            
        # 4. Подготавливаем обновленные данные рынка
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
            
        # 5. Сохраняем в базу данных
        if upd:
            update_lot_fields(lot_id, upd, DB_PATH)
            update_lot_index(lot_id, '4', DB_PATH)
            
        return jsonify({"status": "ok", "message": "Данные объекта и оценка успешно пересчитаны"})
        
    except Exception as e:
        return jsonify({"error": str(e)}), 500

def _slim(lot: dict) -> dict:
    return {'id': lot.get('id'), 'Адрес': lot.get('Адрес') or lot.get('Улица') or '—', 'Площ': lot.get('Площ'), 'Цена': lot.get('Цена'), '_цена': lot.get('_цена'), '_рынок': lot.get('_рынок'), '_скидка': lot.get('_скидка'), '_прибыль': lot.get('_прибыль'), 'Дата': lot.get('Дата'), 'Ссылка': lot.get('Ссылка'), 'ТипИм': lot.get('ТипИм')}
if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--db', default=DEFAULT_DB, help='Путь к SQLite БД')
    ap.add_argument('--port', default=5002, type=int)
    ap.add_argument('--host', default='127.0.0.1')
    args = ap.parse_args()
    DB_PATH = args.db
    if not Path(DB_PATH).exists():
        print(f'⚠️  БД не найдена: {DB_PATH}  (будет создана при первом запуске бота)')
    print(f'🚀  Дашборд: http://{args.host}:{args.port}')
    print(f'📂  БД: {os.path.abspath(DB_PATH)}')
    app.run(host=args.host, port=args.port, debug=False)