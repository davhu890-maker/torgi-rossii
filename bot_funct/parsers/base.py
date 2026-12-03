import json
import logging
import math
import re
from statistics import median, mean, stdev
from typing import Optional
logger = logging.getLogger(__name__)
CITY_CONFIG = {'ростов-на-дону': {'avito_slug': 'rostov-na-donu', 'cian_subdomain': 'rostov', 'cian_region': 4959, 'yandex_region': 'rostovskaya_oblast', 'yandex_city_enc': 'Россия, Ростов-на-Дону', 'yandex_rgid': 211571, 'mirkvartir_city': 'Ростовская+область/Ростов-на-Дону', 'mirkvartir_path': 'Ростовская+область/Ростов-на-Дону'}, 'москва': {'avito_slug': 'moskva', 'cian_subdomain': 'www', 'cian_region': 1, 'yandex_region': 'moskva', 'yandex_city_enc': 'Россия, Москва', 'yandex_rgid': 213, 'mirkvartir_city': 'Москва'}, 'краснодар': {'avito_slug': 'krasnodar', 'cian_subdomain': 'krasnodar', 'cian_region': 4820, 'yandex_region': 'krasnodarskiy_kray', 'yandex_city_enc': 'Россия, Краснодар', 'yandex_rgid': 35, 'mirkvartir_city': 'Краснодарский+край/Краснодар'}}

def get_city_cfg(city: str) -> dict:
    return CITY_CONFIG.get(city.lower().strip(), CITY_CONFIG['ростов-на-дону'])
_LAND_KEYWORDS = ('земельный участок', 'з/у', 'земля', 'участок', 'земельные участки')
_COMMERCIAL_KEYWORDS = ('нежилое', 'офис', 'магазин', 'торговое', 'склад', 'производств', 'помещение свободного', 'свободного назначения', 'псн', 'коммерческ', 'здание', 'строение', 'сооружение', 'кладовая', 'кладовка', 'подсобное помещение')
_HOUSE_KEYWORDS = ('жилой дом', 'дом', 'коттедж', 'таунхаус', 'дача', 'домовладение')
_GARAGE_KEYWORDS = ('гараж', 'машино-место', 'машиноместо', 'бокс')

def get_property_type(lot: dict) -> str:
    tip = str(lot.get('ТипИм') or '').lower()
    desc = str(lot.get('Описание') or '')[:200].lower()
    for text in (tip, desc):
        if not text or text == '—':
            continue
        if any(kw in text for kw in ('квартира', 'комната', 'апартамент')):
            return 'apartment'
        if any(kw in text for kw in _LAND_KEYWORDS):
            return 'land'
        if any(kw in text for kw in _COMMERCIAL_KEYWORDS):
            return 'commercial'
        if any(kw in text for kw in _GARAGE_KEYWORDS):
            return 'garage'
        if any(kw in text for kw in ('жилой дом', 'жилого дома', 'коттедж', 'таунхаус', 'дача', 'домовладение')):
            return 'house'
    return 'apartment'

def epsg3857_to_wgs84(x: float, y: float) -> tuple:
    lon = x / 20037508.34 * 180.0
    lat = math.degrees(2 * math.atan(math.exp(y / 20037508.34 * math.pi)) - math.pi / 2)
    return (lat, lon)

def wgs84_bbox(lat: float, lon: float, radius_m: int=500) -> tuple:
    dlat = radius_m / 111320.0
    dlon = radius_m / (111320.0 * math.cos(math.radians(lat)))
    return (lat - dlat, lon - dlon, lat + dlat, lon + dlon)

def get_coords(lot: dict) -> Optional[tuple]:
    cx, cy = (lot.get('coord_x'), lot.get('coord_y'))
    if not cx or not cy or str(cx) in ('—', '', 'None'):
        return None
    try:
        x, y = (float(cx), float(cy))
        return epsg3857_to_wgs84(x, y) if abs(x) > 180 or abs(y) > 90 else (y, x)
    except (ValueError, TypeError):
        return None

def rooms_params(area: float) -> tuple:
    if area < 30:
        return ((0,), 'студия')
    if area < 45:
        return ((1,), '1к')
    if area < 60:
        return ((1, 2), '1-2к')
    if area < 100:
        return ((2, 3), '2-3к')
    return ((3, 4), '3-4к')

def area_range(area: float, pct: float=0.22) -> tuple:
    lo = max(1, int(area * (1 - pct)))
    hi = max(lo + 1, int(area * (1 + pct)))
    return (lo, hi)

def floor_coef(floor: int, floors: int) -> float:
    if floors <= 0:
        return 1.0
    ratio = floor / floors
    if floor == 1:
        return 0.93
    if floor == floors:
        return 0.95
    if ratio < 0.2:
        return 0.96
    if ratio > 0.8:
        return 0.97
    return 1.02

def floors_match(offer_floors: int, target_floors: int) -> bool:
    if offer_floors <= 0 or target_floors <= 0:
        return True
    if target_floors <= 8:
        return offer_floors == target_floors
    elif target_floors <= 12:
        return abs(offer_floors - target_floors) <= 1
    elif target_floors <= 18:
        return abs(offer_floors - target_floors) <= 2
    else:
        return abs(offer_floors - target_floors) <= 3

def parse_floors_range(s: str) -> tuple:
    if not s:
        return (0, 0)
    nums = re.findall('\\d+', str(s))
    if not nums:
        return (0, 0)
    if len(nums) == 1:
        v = int(nums[0])
        return (v, v)
    return (int(nums[0]), int(nums[-1]))
_STEALTH_JS = "\nObject.defineProperty(navigator, 'webdriver', {get: () => false});\nObject.defineProperty(navigator, 'languages', {get: () => ['ru-RU', 'ru', 'en-US', 'en']});\n"
_STEALTH_HEADERS = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36', 'Accept-Language': 'ru-RU,ru;q=0.9,en-US;q=0.8', 'Accept': 'text/html,application/xhtml+xml,*/*;q=0.8', 'Sec-Fetch-Dest': 'document', 'Sec-Fetch-Mode': 'navigate', 'Sec-Fetch-Site': 'none'}

def new_stealth_page(ctx):
    page = ctx.new_page()
    page.add_init_script(_STEALTH_JS)
    page.set_extra_http_headers(_STEALTH_HEADERS)
    page.set_default_timeout(30000)
    page.set_default_navigation_timeout(45000)
    return page

def _market_headless() -> bool:
    import os
    return os.environ.get('MARKET_HEADLESS', '1').strip().lower() not in ('0', 'false', 'no', 'off')

def new_browser_context(playwright):
    headless = _market_headless()
    browser = playwright.chromium.launch(headless=headless, args=['--disable-blink-features=AutomationControlled', '--no-sandbox', '--disable-dev-shm-usage', '--disable-gpu', '--lang=ru-RU'])
    ctx = browser.new_context(viewport={'width': 1366, 'height': 768}, user_agent=_STEALTH_HEADERS['User-Agent'], locale='ru-RU', timezone_id='Europe/Moscow')
    ctx.set_default_timeout(30000)
    ctx.set_default_navigation_timeout(45000)
    logger.info('Playwright market browser: headless=%s', headless)
    return (browser, ctx)

def valid_offer(price: int, area: float) -> bool:
    return 2 < area < 600 and 100000 < price < 200000000 and (8000 < price / area < 700000)

def extract_offers_json(data, results: list, depth: int=0):
    if depth > 12:
        return
    if isinstance(data, dict):
        price = data.get('price') or data.get('value') or (data.get('bargainTerms') or {}).get('price') or (data.get('priceInfo') or {}).get('price')
        area = data.get('totalArea') or data.get('area') or data.get('total_area')
        if price and area:
            try:
                p, a = (int(float(str(price))), float(str(area)))
                if valid_offer(p, a):
                    floors_raw = data.get('floorsCount') or data.get('floors_count') or (data.get('building') or {}).get('floorsCount') or 0
                    floor_raw = data.get('floorNumber') or data.get('floor') or 0
                    try:
                        fl = int(floors_raw)
                    except (ValueError, TypeError):
                        fl = 0
                    try:
                        f = int(floor_raw)
                    except (ValueError, TypeError):
                        f = 0
                    results.append({'price': p, 'area': a, 'price_m2': round(p / a), 'floors': fl, 'floor': f})
            except (ValueError, TypeError):
                pass
        for v in data.values():
            extract_offers_json(v, results, depth + 1)
    elif isinstance(data, list):
        for item in data:
            extract_offers_json(item, results, depth + 1)

def filter_fakes(prices_m2: list, source_label: str='') -> list:
    """Убирает выбросы. НЕ искажает выборку в сторону дешёвых значений.

    Границы симметричные (Tukey fence: Q1-1.5*IQR .. Q3+1.5*IQR). При полном
    отсеве возвращается ПОЛНЫЙ набор, а не дешёвая половина — иначе медиана
    смещалась вниз и скидка выходила завышенной.
    """
    if not prices_m2:
        return []
    s = sorted((float(p) for p in prices_m2 if p and float(p) > 0))
    if not s:
        return []
    if len(s) < 4:
        return s
    n = len(s)
    q1 = s[n // 4]
    q3 = s[3 * n // 4]
    iqr = q3 - q1
    if iqr <= 0:
        return s
    low = q1 - 1.5 * iqr
    high = q3 + 1.5 * iqr
    label = f' {source_label}' if source_label else ''
    filtered = [p for p in s if low <= p <= high]
    removed = n - len(filtered)
    if removed:
        logger.info('[фильтр%s] убрано %d выбросов из %d (осталось %d)', label, removed, n, len(filtered))
    if filtered:
        return filtered
    if source_label:
        logger.warning('%s: все %d значений вне [%.0f..%.0f], используем полный набор', source_label, n, low, high)
    return s

def source_stat(offers: list, url: str, avito_pm2: Optional[float]=None, house_info: Optional[dict]=None) -> dict:
    pm2_adj = sorted((o.get('price_m2_adj') or o.get('price_m2', 0) for o in offers if (o.get('price_m2_adj') or o.get('price_m2', 0)) > 0))
    if not pm2_adj:
        stat = {'count': 0, 'url': url, 'error': 'нет данных'}
    else:
        med = median(pm2_adj)
        avg = mean(pm2_adj)
        std_val = stdev(pm2_adj) if len(pm2_adj) > 1 else 0
        areas = [o.get('area', 0) for o in offers if o.get('area', 0) > 0]
        area_avg = mean(areas) if areas else 0
        stat = {'count': len(pm2_adj), 'url': url, 'median_m2': round(med), 'mean_m2': round(avg), 'min_m2': pm2_adj[0], 'max_m2': pm2_adj[-1], 'std_m2': round(std_val), 'area_avg': round(area_avg, 1), 'total_est': round(med * area_avg) if area_avg else None, 'offers': sorted(offers, key=lambda o: o.get('price_m2_adj') or o.get('price_m2', 0))}
    if avito_pm2:
        stat['avito_estimate_m2'] = round(avito_pm2)
    if house_info:
        stat['house_info'] = house_info
    return stat


def safe_int(val) -> int:
    try:
        return int(float(str(val).replace(',', '.').replace(' ', '')))
    except (ValueError, TypeError):
        return 0

def safe_float(val) -> float:
    try:
        return float(str(val).replace(',', '.').replace(' ', ''))
    except (ValueError, TypeError):
        return 0.0

def verdict(discount_pct: float, lot_price: float, market_total: float) -> str:
    """Выносит вердикт об инвестиционной привлекательности на основе процента скидки."""
    if discount_pct >= 30:
        return "🔥 Отличная скидка"
    elif discount_pct >= 15:
        return "✅ Хорошая скидка"
    elif discount_pct > 0:
        return "⚖️ В рынке"
    else:
        return "❌ Дороже рынка"

