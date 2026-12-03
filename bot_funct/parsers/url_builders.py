import re
import math
from typing import Optional
from urllib.parse import quote
from .base import get_coords, wgs84_bbox, rooms_params, area_range, get_city_cfg, get_property_type

# --- CIAN ---
_CIAN_PARAMS = {
    'apartment':  {'offer_type': 'flat&object_type%5B0%5D=1',          'def_radius': 400,  'def_area': 50.0,  'area_pct': 0.22, 'zoom': 17},
    'commercial': {'offer_type': 'offices',                            'def_radius': 500,  'def_area': 100.0, 'area_pct': 0.3,  'zoom': 17},
    'land':       {'offer_type': 'land',                               'def_radius': 1000, 'def_area': 0,     'area_pct': 0,    'zoom': 15},
    'house':      {'offer_type': 'suburban&suburban_offer_filter=1',   'def_radius': 1000, 'def_area': 80.0,  'area_pct': 0.3,  'zoom': 14},
    'garage':     {'offer_type': 'garage',                             'def_radius': 1000, 'def_area': 0,     'area_pct': 0,    'zoom': 15}
}

def cian_url(lot: dict, cfg: dict, *, prop_type: str = 'apartment', radius_m: Optional[int] = None) -> str:
    p = _CIAN_PARAMS.get(prop_type, _CIAN_PARAMS['apartment'])
    rad = radius_m if radius_m is not None else p['def_radius']
    
    coords = get_coords(lot)
    sub, reg = cfg['cian_subdomain'], cfg['cian_region']
    
    url_base = f"https://{sub}.cian.ru/cat.php?deal_type=sale&engine_version=2&offer_type={p['offer_type']}&region={reg}"
    
    if p['def_area'] > 0:
        try:
            area = float(str(lot.get('Площ', p['def_area'])).replace(',', '.'))
        except (ValueError, TypeError):
            area = p['def_area']
            
        af, at = area_range(area, pct=p['area_pct'])
        url_base += f"&mintarea={af}&maxtarea={at}&total_area_min={af}&total_area_max={at}"
        
        if prop_type == 'apartment':
            rooms, _ = rooms_params(area)
            url_base += ''.join(f'&room{r}=1' for r in rooms)
            url_base += "&sort=price_asc"
            
    if coords:
        lat, lon = coords
        sw_lat, sw_lon, ne_lat, ne_lon = wgs84_bbox(lat, lon, rad)
        bbox = f"{sw_lat:.8f}%2C{sw_lon:.8f}%2C{ne_lat:.8f}%2C{ne_lon:.8f}"
        center = f"{lat:.10f}%2C{lon:.10f}"
        return f"{url_base}&bbox={bbox}&center={center}&zoom={p['zoom']}"
        
    return url_base

# --- YANDEX ---
_YANDEX_PARAMS = {
    'apartment':  {'path': 'kvartira/vtorichniy-rynok', 'def_area': 50.0,  'area_pct': 0.22},
    'commercial': {'path': 'kommercheskaya-nedvizhimost', 'def_area': 100.0, 'area_pct': 0.3},
    'land':       {'path': 'uchastok',                    'def_area': 0,     'area_pct': 0},
    'house':      {'path': 'dom',                         'def_area': 80.0,  'area_pct': 0.3},
    'garage':     {'path': 'garazh',                      'def_area': 0,     'area_pct': 0}
}

def yandex_url(lot: dict, cfg: dict, *, prop_type: str = 'apartment') -> str:
    p = _YANDEX_PARAMS.get(prop_type, _YANDEX_PARAMS['apartment'])
    city_enc = cfg['yandex_city_enc']
    rgid = cfg.get('yandex_rgid', 211571)
    
    addr_parts = [city_enc]
    street = lot.get('Улица') or ''
    tip_ul = lot.get('Тип улицы') or 'улица'
    house = lot.get('Дом') or ''

    if prop_type not in ('house', 'land'):
        if street and street != '—': addr_parts.append(f"{tip_ul} {street}")
        if prop_type in ('apartment', 'commercial') and house and house != '—': addr_parts.append(house)
    elif prop_type == 'land':
        if street and street != '—': addr_parts.append(f"{tip_ul} {street}")

    full_addr = ', '.join(addr_parts)
    url = f"https://realty.yandex.ru/rostovskaya_oblast/kupit/{p['path']}/?unifiedAddress={quote(full_addr)}&rgid={rgid}&type=SELL&route=search"
    
    if p['def_area'] > 0:
        try:
            area = float(str(lot.get('Площ', p['def_area'])).replace(',', '.'))
            af, at = area_range(area, pct=p['area_pct'])
        except (ValueError, TypeError):
            # Fallback behavior depending on the property type
            af, at = (30, 80) if prop_type == 'apartment' else (int(p['def_area']*0.5), int(p['def_area']*2))
        url += f"&minArea={af}&maxArea={at}"
        
    if prop_type == 'apartment':
        url += "&category=APARTMENT"
        
    return url

def yandex_bbox_url(lot: dict, cfg: dict, radius_m: int = 300) -> Optional[str]:
    coords = get_coords(lot)
    if not coords: return None
    lat, lon = coords
    try:
        area = float(str(lot.get('Площ', '50')).replace(',', '.'))
    except (ValueError, TypeError):
        area = 50.0
    af, at = area_range(area)
    
    dlat = radius_m / 111320.0
    dlon = radius_m / (111320.0 * math.cos(math.radians(lat)))
    
    rgid = cfg.get('yandex_rgid', 211571)
    return f"https://realty.yandex.ru/rostovskaya_oblast/kupit/kvartira/vtorichniy-rynok/?leftLongitude={lon-dlon:.6f}&topLatitude={lat+dlat:.6f}&rightLongitude={lon+dlon:.6f}&bottomLatitude={lat-dlat:.6f}&rgid={rgid}&type=SELL&newFlat=NO&minArea={af}&maxArea={at}"

# --- AVITO ---
_AVITO_PARAMS = {
    'apartment':  {'path': 'kvartiry/prodam', 'use_house': True},
    'commercial': {'path': 'kommercheskaya_nedvizhimost/prodam', 'use_house': True},
    'land':       {'path': 'zemelnye_uchastki/prodam', 'use_house': False},
    'house':      {'path': 'doma_dachi_kottedzhi/prodam', 'use_house': False},
    'garage':     {'path': 'garazhi_i_mashinomesta/prodam', 'use_house': False}
}

def avito_url(lot: dict, cfg: dict, *, prop_type: str = 'apartment') -> str:
    p = _AVITO_PARAMS.get(prop_type, _AVITO_PARAMS['apartment'])
    slug = cfg['avito_slug']
    
    q = ""
    if prop_type in ('apartment', 'commercial'):
        street = lot.get('Улица') or ''
        house = lot.get('Дом') or ''
        tip_ul = lot.get('Тип улицы') or ''
        
        if street and street not in ('—', ''):
            abbr = {'улица': 'ул', 'проспект': 'пр-т', 'переулок': 'пер', 'шоссе': 'ш', 'бульвар': 'б-р', 'набережная': 'наб', 'площадь': 'пл', 'проезд': 'пр-д'}.get(tip_ul, '')
            q = f"{abbr} {street}".strip().lower() if abbr else street.strip().lower()
            if p['use_house'] and house and house not in ('—', ''):
                q = f"{q} {house}".strip()
        else:
            addr = lot.get('Адрес') or ''
            m = re.search(r'(?:ул\.|пр-т|ш\.|пер\.)\s+([^,]+)', addr)
            q = m.group(0).strip() if m else addr[:40]
    else:
        street_or_addr = lot.get('Улица') or lot.get('Адрес') or ''
        q = street_or_addr[:50] if street_or_addr and street_or_addr != '—' else ''

    base = f"https://www.avito.ru/{slug}/{p['path']}"
    return f"{base}?cd=1&q={quote(q)}" if q else f"{base}?cd=1"

# --- MIRKVARTIR & MOVE (Без изменений, так как у них нет разделения по типам) ---
def mirkvartir_url(lot: dict, cfg: dict, radius_m: int=600) -> Optional[str]:
    city_path = cfg.get('mirkvartir_city', 'Ростовская+область/Ростов-на-Дону')
    try:
        area = float(str(lot.get('Площ', '50')).replace(',', '.'))
        af, at = area_range(area)
    except (ValueError, TypeError):
        af, at = (30, 80)
    coords = get_coords(lot)
    if coords:
        lat, lon = coords
        sw_lat, sw_lon, ne_lat, ne_lon = wgs84_bbox(lat, lon, radius_m)
        bounds = f'{sw_lat:.6f},{sw_lon:.6f},{ne_lat:.6f},{ne_lon:.6f}'
        return f'https://www.mirkvartir.ru/{city_path}/%D0%BD%D0%B0+%D0%BA%D0%B0%D1%80%D1%82%D0%B5/?bounds={bounds}&deal=1&object=1&areaFrom={af}&areaTo={at}&types=1'
    street = lot.get('Улица') or ''
    if street and street != '—':
        return f'https://www.mirkvartir.ru/{city_path}/?deal=1&object=1&areaFrom={af}&areaTo={at}&types=1&q={quote(street)}'
    return f'https://www.mirkvartir.ru/{city_path}/?deal=1&object=1&areaFrom={af}&areaTo={at}&types=1'

_MOVE_SUBDOMAIN_MAP = {'ростов-на-дону': 'rnd', 'москва': 'www', 'краснодар': 'krd', 'санкт-петербург': 'spb', 'новосибирск': 'nsk', 'екатеринбург': 'ekb', 'казань': 'kzn', 'нижний новгород': 'nn', 'воронеж': 'vrn', 'волгоград': 'vlg', 'сочи': 'sochi'}

def move_url(lot: dict, radius_m: int=600) -> Optional[str]:
    coords = get_coords(lot)
    if not coords: return None
    lat, lon = coords
    sw_lat, sw_lon, ne_lat, ne_lon = wgs84_bbox(lat, lon, radius_m)
    try:
        area = float(str(lot.get('Площ', '50')).replace(',', '.'))
    except (ValueError, TypeError):
        area = 50.0
    af, at = area_range(area)
    city = (lot.get('Город') or 'Ростов-на-Дону').strip()
    sub = _MOVE_SUBDOMAIN_MAP.get(city.lower(), 'rnd')
    params = f'coords%5B0%5D%5Bx%5D={sw_lon:.15f}&coords%5B0%5D%5By%5D={ne_lat:.15f}&coords%5B1%5D%5Bx%5D={ne_lon:.15f}&coords%5B1%5D%5By%5D={sw_lat:.15f}&map_center={lat},{lon}&zoom=18&square_max={int(at)}&square_min={int(af)}'
    return f'https://{sub}.move.ru/kvartiry/ot_sobstvennika/ot_agentstv/?{params}'

# --- BUILD LINKS ---
def build_links(lot: dict) -> list:
    city = (lot.get('Город') or 'Ростов-на-Дону').strip()
    cfg = get_city_cfg(city)
    prop_type = get_property_type(lot)
    
    names = {'commercial': 'нежилое', 'land': 'участок', 'house': 'дом', 'garage': 'гараж', 'apartment': ''}
    suffix = f" ({names[prop_type]})" if prop_type != 'apartment' else ""
    
    links = [
        {'name': f'ЦИАН{suffix}', 'url': cian_url(lot, cfg, prop_type=prop_type)},
        {'name': f'Яндекс{suffix}', 'url': yandex_url(lot, cfg, prop_type=prop_type)},
        {'name': f'Авито{suffix}', 'url': avito_url(lot, cfg, prop_type=prop_type)}
    ]
    
    if prop_type == 'apartment':
        mk_url = mirkvartir_url(lot, cfg)
        if mk_url: links.append({'name': 'МирКвартир', 'url': mk_url})
        mv_url = move_url(lot)
        if mv_url: links.append({'name': 'Move.ru', 'url': mv_url})
        bbox_url = yandex_bbox_url(lot, cfg)
        if bbox_url: links.append({'name': 'Яндекс (bbox)', 'url': bbox_url})
        
    return links
