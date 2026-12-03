import configparser
import math
import logging
from typing import Optional
logger = logging.getLogger(__name__)

def _default_config_path() -> str:
    try:
        from paths import CONFIG_PATH
        return str(CONFIG_PATH)
    except ImportError:
        return 'cfg/config_torgi.txt'

def load_filter_config(cfg_path: str | None=None) -> dict:
    if cfg_path is None:
        cfg_path = _default_config_path()
    cfg = configparser.ConfigParser()
    cfg.read(cfg_path, encoding='utf-8')
    sec = 'FILTER'

    def _list(key: str) -> list:
        raw = cfg.get(sec, key, fallback='').strip()
        if not raw:
            return []
        return [x.strip().lower() for x in raw.split(',') if x.strip()]
    return {'blocked_types': _list('blocked_types'), 'blocked_sections': _list('blocked_sections'), 'skip_dolevaya': cfg.getboolean(sec, 'skip_dolevaya', fallback=True), 'distance_filter': cfg.getboolean(sec, 'distance_filter', fallback=False), 'center_lat': cfg.getfloat(sec, 'center_lat', fallback=47.2224), 'center_lon': cfg.getfloat(sec, 'center_lon', fallback=39.7186), 'max_distance_km': cfg.getfloat(sec, 'max_distance_km', fallback=20.0), 'max_price': cfg.getfloat(sec, 'max_price', fallback=0.0), 'min_price': cfg.getfloat(sec, 'min_price', fallback=0.0)}

def epsg3857_to_wgs84(x: float, y: float) -> tuple:
    lon = x / 20037508.34 * 180.0
    lat = math.degrees(2 * math.atan(math.exp(y / 20037508.34 * math.pi)) - math.pi / 2)
    return (lat, lon)

def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    R = 6371.0
    d_lat = math.radians(lat2 - lat1)
    d_lon = math.radians(lon2 - lon1)
    a = math.sin(d_lat / 2) ** 2 + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(d_lon / 2) ** 2
    return R * 2 * math.asin(math.sqrt(a))

def get_lot_distance(lot: dict, center_lat: float, center_lon: float) -> Optional[float]:
    cx = lot.get('coord_x')
    cy = lot.get('coord_y')
    if not cx or not cy or str(cx) in ('—', '', 'None') or (str(cy) in ('—', '', 'None')):
        return None
    try:
        x, y = (float(cx), float(cy))
        if abs(x) > 180 or abs(y) > 90:
            lat, lon = epsg3857_to_wgs84(x, y)
        else:
            lat, lon = (y, x)
        return haversine_km(center_lat, center_lon, lat, lon)
    except (ValueError, TypeError):
        return None

def filter_lots(lots: list, cfg: dict) -> list:
    blocked_types = cfg['blocked_types']
    blocked_sections = cfg['blocked_sections']
    skip_dolevaya = cfg.get('skip_dolevaya', True)
    do_distance = cfg['distance_filter']
    center_lat = cfg['center_lat']
    center_lon = cfg['center_lon']
    max_km = cfg['max_distance_km']
    max_price = cfg.get('max_price', 0.0)
    min_price = cfg.get('min_price', 0.0)
    result = []
    skipped_type = 0
    skipped_section = 0
    skipped_dist = 0
    skipped_price = 0
    skipped_dolya = 0
    no_coords = 0
    for lot in lots:
        lot_id = lot.get('Лот') or lot.get('id') or '?'
        if skip_dolevaya:
            ogran = str(lot.get('Огранич') or '').lower()
            tip = str(lot.get('ТипИм') or '').lower()
            if 'доля' in ogran or 'долев' in ogran or 'доля' in tip:
                skipped_dolya += 1
                logger.info('BLOCKED долевая: лот %s | Огранич=%s  ТипИм=%s', lot_id, lot.get('Огранич'), lot.get('ТипИм'))
                continue
        if blocked_types:
            tip_val = str(lot.get('ТипИм') or '').lower().strip()
            if any((t in tip_val for t in blocked_types)):
                skipped_type += 1
                logger.info("BLOCKED тип: '%s' | лот %s", tip_val, lot_id)
                continue
        if blocked_sections:
            sec_val = str(lot.get('Секция') or '').lower().strip()
            if any((s in sec_val for s in blocked_sections)):
                skipped_section += 1
                logger.info("BLOCKED секция: '%s' | лот %s", sec_val, lot_id)
                continue
        if max_price > 0 or min_price > 0:
            try:
                from utils import parse_price
                price_val = parse_price(lot.get('Цена'))
                if max_price > 0 and price_val > max_price:
                    skipped_price += 1
                    logger.info('BLOCKED цена > макс: %.0f > %.0f | лот %s', price_val, max_price, lot_id)
                    continue
                if min_price > 0 and price_val > 0 and (price_val < min_price):
                    skipped_price += 1
                    logger.info('BLOCKED цена < мин: %.0f < %.0f | лот %s', price_val, min_price, lot_id)
                    continue
            except (ValueError, TypeError):
                pass
        if do_distance and max_km > 0:
            dist = get_lot_distance(lot, center_lat, center_lon)
            if dist is None:
                no_coords += 1
                lot['distance_km'] = None
                skipped_dist += 1
                logger.info('BLOCKED нет координат (distance_filter=true) | лот %s', lot_id)
                continue
            lot['distance_km'] = round(dist, 1)
            if dist > max_km:
                skipped_dist += 1
                logger.info('BLOCKED расстояние: %.1f км > %.1f км | лот %s', dist, max_km, lot_id)
                continue
        else:
            dist = get_lot_distance(lot, center_lat, center_lon)
            lot['distance_km'] = round(dist, 1) if dist is not None else None
        result.append(lot)
    logger.info('🔽 Фильтр итог: входящих=%d прошло=%d (заблок: тип=%d секция=%d долевые=%d цена=%d расст=%d [нет_коорд=%d])', len(lots), len(result), skipped_type, skipped_section, skipped_dolya, skipped_price, skipped_dist, no_coords)
    return result

