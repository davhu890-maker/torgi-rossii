import argparse
import json
import re
import sys
import time
import logging
import math
from typing import Optional
import requests
_OSM_LAST_REQUEST = 0.0
_OSM_MIN_INTERVAL = 5.0
_OSM_MAX_RETRIES = 2
_NSPD_VERIFY_SSL = True
logger = logging.getLogger(__name__)
NSPD_URL = 'https://nspd.gov.ru/api/geoportal/v2/search/geoportal'
THEMATIC_OKS = 1
THEMATIC_LAND = 2
HEADERS = {'Accept': 'application/json, text/plain, */*', 'Accept-Language': 'ru-RU,ru;q=0.9', 'Referer': 'https://nspd.gov.ru/map?thematic=PKK', 'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'}
_STREET_TYPES = {
    'улица': 'улица', 'ул.': 'улица', 'ул ': 'улица',
    'проспект': 'проспект', 'пр-кт': 'проспект', 'пр-т': 'проспект', 'пр-кт ': 'проспект', 'пр-т ': 'проспект',
    'переулок': 'переулок', 'пер.': 'переулок', 'пер ': 'переулок',
    'шоссе': 'шоссе', 'бульвар': 'бульвар', 'набережная': 'набережная', 'наб.': 'набережная',
    'площадь': 'площадь', 'пл.': 'площадь', 'проезд': 'проезд', 'пр-д': 'проезд',
    'микрорайон': 'микрорайон', 'мкр.': 'микрорайон'
}

def _log_field_change(field: str, old_val: str, new_val: str, source: str='скрипт'):
    if old_val == '—' or old_val == '':
        logger.info(f"ЗАМЕНА: поле '{field}' установлено в '{new_val}' (источник: {source})")
    else:
        logger.info(f"ЗАМЕНА: поле '{field}' заменено с '{old_val}' на '{new_val}' (источник: {source})")

def _nspd_request(cadastral: str, thematic_id: int, timeout: int=20) -> Optional[dict]:
    global _NSPD_VERIFY_SSL
    params = {'thematicSearchId': thematic_id, 'query': cadastral}
    try:
        try:
            resp = requests.get(NSPD_URL, params=params, headers=HEADERS, timeout=timeout, verify=_NSPD_VERIFY_SSL)
        except requests.exceptions.SSLError as ssl_err:
            if _NSPD_VERIFY_SSL:
                logger.warning('НСПД SSL verify failed (%s) — переключаемся на verify=False', ssl_err)
                _NSPD_VERIFY_SSL = False
                import urllib3
                urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
            resp = requests.get(NSPD_URL, params=params, headers=HEADERS, timeout=timeout, verify=False)
        resp.raise_for_status()
        return resp.json()
    except Exception as e:
        logger.debug('НСПД thematicSearchId=%s: %s', thematic_id, e)
        return None

def _flatten_options(attrs: dict) -> dict:
    options = attrs.get('options')
    if isinstance(options, str) and options.strip().startswith('{'):
        try:
            options = json.loads(options)
        except:
            pass
    if isinstance(options, dict):
        for k, v in options.items():
            if v is not None and k not in attrs:
                attrs[k] = v
    for field in list(attrs.keys()):
        val = attrs[field]
        if isinstance(val, str) and val.strip().startswith('{') and (':' in val):
            try:
                parsed = json.loads(val)
                if isinstance(parsed, dict):
                    attrs[field] = parsed
            except:
                pass
    return attrs

def _parse_floor(floor_raw) -> str:
    if floor_raw is None:
        return '—'
    if isinstance(floor_raw, list):
        floor_raw = floor_raw[0] if floor_raw else ''
    s = str(floor_raw).strip()
    if 'цоколь' in s.lower():
        return 'цок'
    m = re.match('(\\d+)', s)
    return m.group(1) if m else s or '—'

def _get_building_data_osm(lat: float, lon: float, radius: int=40) -> dict:
    overpass_url = 'https://overpass-api.de/api/interpreter'
    overpass_query = f'[out:json][timeout:20];(way["building"](around:{radius},{lat:.8f},{lon:.8f});relation["building"](around:{radius},{lat:.8f},{lon:.8f}););out tags;'
    osm_headers = {'Accept': 'application/json', 'User-Agent': 'NSPD_Building_Data_Fetcher/2.7'}
    result = {'levels': None, 'year': None}
    global _OSM_LAST_REQUEST
    now = time.monotonic()
    if now - _OSM_LAST_REQUEST < _OSM_MIN_INTERVAL:
        time.sleep(_OSM_MIN_INTERVAL - (now - _OSM_LAST_REQUEST))
    delay = 10
    for attempt in range(1, _OSM_MAX_RETRIES + 1):
        try:
            _OSM_LAST_REQUEST = time.monotonic()
            response = requests.get(overpass_url, params={'data': overpass_query}, headers=osm_headers, timeout=12)
            if response.status_code == 429:
                retry_after = int(response.headers.get('Retry-After', delay))
                logger.warning(f'OSM 429 ждём {retry_after} сек (попытка {attempt}/{_OSM_MAX_RETRIES})')
                if attempt < _OSM_MAX_RETRIES:
                    time.sleep(retry_after)
                delay = min(delay * 2, 60)
                continue
            if response.status_code >= 500:
                logger.warning(f'OSM {response.status_code} ждём {delay} сек (попытка {attempt}/{_OSM_MAX_RETRIES})')
                if attempt < _OSM_MAX_RETRIES:
                    time.sleep(delay)
                delay = min(delay * 2, 60)
                continue
            response.raise_for_status()
            data = response.json()
            for element in data.get('elements', []):
                tags = element.get('tags', {})
                if not result['levels'] and 'building:levels' in tags:
                    result['levels'] = str(tags['building:levels'])
                if not result['year']:
                    year_val = tags.get('start_date') or tags.get('year_of_construction')
                    if year_val:
                        m = re.search('\\b(19|20)\\d{2}\\b', str(year_val))
                        if m:
                            result['year'] = m.group(0)
                if result['levels'] and result['year']:
                    break
            return result
        except Exception as e:
            logger.warning(f'OSM ошибка (попытка {attempt}/{_OSM_MAX_RETRIES}): {e}')
            if attempt < _OSM_MAX_RETRIES:
                time.sleep(delay)
            delay = min(delay * 2, 60)
    return result

def _parse_readable_address(addr: str) -> dict:
    result = {'Город': '—', 'Тип улицы': '—', 'Улица': '—', 'Дом': '—', 'Квартира': '—', 'Адрес': '—'}
    if not addr or addr == '—':
        return result
    if 'почтовый адрес ориентира:' in addr.lower():
        addr = re.split(r'почтовый адрес ориентира:\s*', addr, flags=re.I)[-1].strip()
    original_addr = addr
    addr = re.sub('\\s+', ' ', addr).strip()
    addr = re.sub('\\b(лит|литера)\\b\\.?\\s*', '', addr, flags=re.IGNORECASE)
    clean = re.sub('^(Россия|Российская Федерация),?\\s*', '', addr, flags=re.IGNORECASE).strip()
    clean = re.sub('^([\\w\\s\\-]+(область|обл|край|республика|респ|округ|ао)),?\\s*', '', clean, flags=re.IGNORECASE).strip()
    parts = [p.strip() for p in clean.split(',')]
    PRIORITY_CITIES = ['Ростов-на-Дону', 'Москва', 'Санкт-Петербург', 'Севастополь', 'Новосибирск', 'Екатеринбург', 'Нижний Новгород', 'Казань', 'Краснодар', 'Сочи', 'Воронеж', 'Волгоград']
    priority_city_found = None
    for pc in PRIORITY_CITIES:
        if pc.lower() in addr.lower():
            priority_city_found = pc
            break
    city_part_index = -1
    if priority_city_found:
        result['Город'] = priority_city_found
        _log_field_change('Город', '—', priority_city_found, f"приоритетный город из '{original_addr}'")
        for i, part in enumerate(parts):
            if priority_city_found.lower() in part.lower():
                city_part_index = i
                break
    elif parts:
        city_raw = parts[0]
        city_clean = re.sub('^(город|г\\.|г\\s+|посёлок|пос\\.|село|с\\.)\\s*', '', city_raw, flags=re.IGNORECASE).strip()
        city_val = city_clean or city_raw
        result['Город'] = city_val
        _log_field_change('Город', '—', city_val, f"из адресной строки: '{original_addr}'")
    street_index = -1
    start_search_idx = max(1, city_part_index + 1)
    for i, part in enumerate(parts[start_search_idx:], start=start_search_idx):
        part_l = part.lower().strip()
        matched = False
        for pattern, street_type in _STREET_TYPES.items():
            if part_l.startswith(pattern.lower()):
                result['Тип улицы'] = street_type
                result['Улица'] = re.sub('^' + re.escape(pattern), '', part, flags=re.IGNORECASE).strip()
                _log_field_change('Улица', '—', result['Улица'], f'из адресной строки (тип {pattern})')
                _log_field_change('Тип улицы', '—', street_type, f'из адресной строки')
                matched = True
                street_index = i
                break
            if part_l.endswith(pattern.lower()):
                result['Тип улицы'] = street_type
                result['Улица'] = re.sub('' + re.escape(pattern) + '$', '', part, flags=re.IGNORECASE).strip()
                _log_field_change('Улица', '—', result['Улица'], f'из адресной строки (тип {pattern})')
                _log_field_change('Тип улицы', '—', street_type, f'из адресной строки')
                matched = True
                street_index = i
                break
        if matched:
            break
    house_num = struct_num = premise_num = ''
    search_parts = parts[start_search_idx:] if start_search_idx < len(parts) else parts
    for part in search_parts:
        if not house_num:
            m_house = re.search('(?:\\b(?:д|дом)\\b\\.?|№)\\s*(\\d+(?:\\s*[а-яА-Яa-zA-Z]\\b|/\\d+)?)', part, re.IGNORECASE)
            if m_house:
                house_num = re.sub('\\s+', '', m_house.group(1)).rstrip('.,')
        if not struct_num:
            m_struct = re.search('\\b(?:стр|строение|корп|корпус)\\b\\.?\\s*(\\S+)', part, re.IGNORECASE)
            if m_struct:
                struct_num = m_struct.group(1).rstrip('.,')
        if not premise_num:
            m_premise = re.search('\\b(?:кв|квартира|пом|помещение|комн|комната)\\b\\.?\\s*(\\S+)', part, re.IGNORECASE)
            if m_premise:
                premise_num = m_premise.group(1).rstrip('.,')
    if not house_num and street_index != -1:
        for part in parts[street_index + 1:]:
            if re.search('(?:кв|квар|пом|помещ|комн|офис|стр|строен|корп)', part, re.IGNORECASE):
                continue
            m = re.search('^\\s*(\\d+[а-яА-Яa-zA-Z]?(?:[/\\s\\-]\\d+)?)\\s*$', part)
            if m:
                house_num = m.group(1).rstrip('.,')
                break
    if house_num:
        result['Дом'] = f'{house_num}/{struct_num}' if struct_num else house_num
        _log_field_change('Дом', '—', result['Дом'], f'из адресной строки')
    if premise_num:
        result['Квартира'] = premise_num
        _log_field_change('Квартира', '—', premise_num, f'из адресной строки')
    return result

def _enrich_address_from_attrs(addr_dict: dict, attrs: dict) -> dict:
    mapping = {'Город': ['city', 'locality', 'city_name', 'town', 'settlement', 'адрес.город', 'адрес.населенныйПункт'], 'Улица': ['street', 'street_name', 'road', 'адрес.улица'], 'Дом': ['house', 'house_number', 'building', 'building_number', 'адрес.дом'], 'Квартира': ['flat', 'apartment', 'room', 'office', 'premise', 'адрес.квартира', 'адрес.помещение']}
    for field, possible_keys in mapping.items():
        old_val = addr_dict[field]
        if old_val == '—':
            for key in possible_keys:
                val = attrs.get(key)
                if val and str(val).strip() and (str(val).strip() != '—'):
                    new_val = str(val).strip()
                    addr_dict[field] = new_val
                    _log_field_change(field, old_val, new_val, f"атрибут НСПД '{key}'")
                    break
    if addr_dict['Улица'] != '—' and addr_dict['Тип улицы'] == '—':
        street_lower = addr_dict['Улица'].lower()
        for pattern, stype in _STREET_TYPES.items():
            if street_lower.startswith(pattern.lower()) or street_lower.endswith(pattern.lower()):
                old_type = addr_dict['Тип улицы']
                addr_dict['Тип улицы'] = stype
                addr_dict['Улица'] = re.sub('^' + re.escape(pattern), '', addr_dict['Улица'], flags=re.IGNORECASE).strip()
                addr_dict['Улица'] = re.sub('' + re.escape(pattern) + '$', '', addr_dict['Улица'], flags=re.IGNORECASE).strip()
                _log_field_change('Тип улицы', old_type, stype, f"определение из названия улицы '{pattern}'")
                break
        if addr_dict['Тип улицы'] == '—':
            addr_dict['Тип улицы'] = 'улица'
            _log_field_change('Тип улицы', '—', 'улица', 'значение по умолчанию')
    return addr_dict

def fetch_nspd_all(cadastral: str, timeout: int=20) -> Optional[dict]:
    best = None
    for thematic_id, source_name in [(THEMATIC_OKS, 'ОКС'), (THEMATIC_LAND, 'Участок')]:
        raw = _nspd_request(cadastral, thematic_id, timeout)
        if not raw:
            continue
        features = raw.get('data', {}).get('features') or raw.get('features') or raw.get('result', {}).get('features') or raw.get('items') or raw.get('results') or (raw if isinstance(raw, list) else [])
        if not features:
            continue
        matched = None
        for feat in features:
            props = feat.get('properties') or feat.get('attrs') or feat
            cn = props.get('cn') or props.get('cad_number') or props.get('cadNumber') or props.get('number') or ''
            if str(cn).replace(' ', '') == cadastral.replace(' ', ''):
                matched = feat
                break
        if not matched and features:
            matched = features[0]
        if not matched:
            continue
        attrs = {}
        for key in ('properties', 'attrs', 'attributes'):
            if key in matched and isinstance(matched[key], dict):
                attrs.update(matched[key])
        for k, v in matched.items():
            if k not in ('geometry', 'type', 'properties', 'attrs', 'attributes'):
                attrs.setdefault(k, v)
        attrs = _flatten_options(attrs)
        geometry = matched.get('geometry') or matched.get('center') or {}
        candidate = {'raw_json': raw, 'attrs': attrs, 'geometry': geometry, 'source': source_name}
        if best is None or len(attrs) > len(best['attrs']):
            best = candidate
        time.sleep(0.3)
    return best

def get_nspd_data(cadastral: str, current_tip_im: Optional[str]=None) -> Optional[dict]:
    result = fetch_nspd_all(cadastral)
    if not result:
        return None
    attrs = result.get('attrs', {})

    def g(*keys):
        for k in keys:
            v = attrs.get(k)
            if v not in (None, '', '—', 'null', []):
                return str(v)
        return '—'
    area_raw = attrs.get('area') or attrs.get('area_value')
    area_str = '—'
    area_float = 0.0
    if area_raw is not None:
        try:
            area_float = float(str(area_raw).replace(',', '.'))
            area_str = str(area_float)
            _log_field_change('Площ', '—', area_str, 'атрибут НСПД area/area_value')
        except:
            area_str = str(area_raw)
            _log_field_change('Площ', '—', area_str, 'атрибут НСПД (нечисловой)')
    floor_raw = attrs.get('floor')
    floor_str = _parse_floor(floor_raw)
    if floor_str != '—':
        _log_field_change('Этаж', '—', floor_str, 'атрибут НСПД floor')
    floors_str = g('floors', 'levels_count')
    if floors_str != '—':
        _log_field_change('Этажей', '—', floors_str, 'атрибут НСПД floors/levels_count')
    year_str = g('year_built', 'year_commisioning')
    if year_str != '—':
        _log_field_change('Дом год', '—', year_str, 'атрибут НСПД year_built/year_commisioning')
    cost_raw = attrs.get('cost_value') or attrs.get('cad_cost')
    cenak_str = '—'
    cost_float = 0.0
    if cost_raw is not None:
        try:
            cost_float = float(str(cost_raw).replace(',', '.').replace(' ', ''))
            cenak_str = str(round(cost_float, 2))
            _log_field_change('Ценакад', '—', cenak_str, 'атрибут НСПД cost_value/cad_cost')
        except:
            cenak_str = str(cost_raw)
            _log_field_change('Ценакад', '—', cenak_str, 'атрибут НСПД (нечисловой)')
    cost_index_raw = attrs.get('cost_index')
    cost_index_str = '—'
    if cost_index_raw is not None:
        try:
            cost_index_str = str(round(float(cost_index_raw) / 1000, 1))
            _log_field_change('м2кад (индекс)', '—', cost_index_str, 'атрибут НСПД cost_index')
        except:
            cost_index_str = str(cost_index_raw)
    m2kad_str = '—'
    if area_float > 0 and cost_float > 0:
        m2kad_raw = cost_float / area_float
        m2kad_str = str(round(m2kad_raw / 1000, 1))
        _log_field_change('м2кад', '—', m2kad_str, 'расчёт (цена/площадь)')
    elif cost_index_str != '—':
        m2kad_str = cost_index_str
        _log_field_change('м2кад', '—', m2kad_str, 'из cost_index')
    tip_im = g('params_type', 'build_record_type_value', 'type_name', 'oks_type', 'type', 'categoryName')
    v_low = tip_im.lower()
    if 'земельный участок' in v_low:
        tip_im = 'земельный участок'
    if current_tip_im and current_tip_im not in ('—', ''):
        tip_im = current_tip_im
        logger.debug(f'ТипИм сохранён из исходных данных: {tip_im}')
    elif tip_im != '—':
        _log_field_change('ТипИм', '—', tip_im, 'атрибут НСПД')
    sobsv = g('ownership_type', 'rights_type')
    if sobsv != '—':
        _log_field_change('Собсв', '—', sobsv, 'атрибут НСПД ownership_type/rights_type')
    readable = attrs.get('readable_address') or attrs.get('address') or attrs.get('addr') or '—'
    addr_parts = _parse_readable_address(readable)
    addr_parts = _enrich_address_from_attrs(addr_parts, attrs)
    if addr_parts['Город'] == '—':
        city_from_attrs = attrs.get('city') or attrs.get('locality') or attrs.get('city_name')
        if city_from_attrs and city_from_attrs != '—':
            old = addr_parts['Город']
            new = str(city_from_attrs)
            addr_parts['Город'] = new
            _log_field_change('Город', old, new, 'атрибут city/locality/city_name')
    if addr_parts['Улица'] == '—':
        street_from_attrs = attrs.get('street') or attrs.get('street_name')
        if street_from_attrs and street_from_attrs != '—':
            old = addr_parts['Улица']
            new = str(street_from_attrs)
            addr_parts['Улица'] = new
            _log_field_change('Улица', old, new, 'атрибут street/street_name')
    final_addr_parts = []
    if addr_parts['Город'] != '—':
        final_addr_parts.append(f'г. {addr_parts['Город']}')
    if addr_parts['Улица'] != '—':
        t = addr_parts['Тип улицы']
        abbr = {'улица': 'ул.', 'проспект': 'пр-т', 'переулок': 'пер.', 'шоссе': 'ш.', 'бульвар': 'б-р', 'набережная': 'наб.', 'площадь': 'пл.', 'проезд': 'пр-д', 'микрорайон': 'мкр.'}.get(t, t)
        final_addr_parts.append(f'{abbr} {addr_parts['Улица']}')
    if addr_parts['Дом'] != '—':
        final_addr_parts.append(f'д. {addr_parts['Дом']}')
    if addr_parts['Квартира'] != '—':
        final_addr_parts.append(f'кв. {addr_parts['Квартира']}')
    addr_parts['Адрес'] = ', '.join(final_addr_parts) if final_addr_parts else readable
    if addr_parts['Адрес'] != '—':
        _log_field_change('Адрес', '—', addr_parts['Адрес'], 'сборка из компонентов')
    if not (current_tip_im and current_tip_im not in ('—', '')):
        # Добавляем вариации написания машино-мест и паркингов
        garage_keywords = ['гараж', 'бокс', 'машино-место', 'машиноместо', 'паркинг']
        is_garage = False
        for key in ['building_name', 'name']:
            val = attrs.get(key)
            if val and isinstance(val, str):
                if any((kw in val.lower() for kw in garage_keywords)):
                    is_garage = True
                    logger.info(f'Обнаружен гараж по полю {key}: {val}')
                    break
        if not is_garage:
            addr_to_check = addr_parts['Адрес'] if addr_parts['Адрес'] != '—' else readable
            if addr_to_check and any((kw in addr_to_check.lower() for kw in garage_keywords)):
                is_garage = True
                logger.info(f'Обнаружен гараж по адресу: {addr_to_check}')
        if is_garage:
            old_tip = tip_im
            tip_im = 'гараж'
            _log_field_change('ТипИм', old_tip, tip_im, 'обнаружение гаража/бокса в названии или адресе')
    coord_x, coord_y = ('—', '—')
    lat_wgs, lon_wgs = (None, None)
    geom = result.get('geometry', {})
    if isinstance(geom, dict):
        coords = geom.get('coordinates')
        if coords:
            try:
                flat = coords
                while isinstance(flat, list) and len(flat) == 1 and isinstance(flat[0], list):
                    flat = flat[0]
                if isinstance(flat, list) and len(flat) >= 2:
                    x, y = (flat[0], flat[1])
                    if isinstance(x, list):
                        all_pts = []

                        def _collect(obj):
                            if isinstance(obj, list):
                                if obj and isinstance(obj[0], (int, float)):
                                    all_pts.append(obj)
                                else:
                                    for item in obj:
                                        _collect(item)
                        _collect(flat)
                        if all_pts:
                            x = sum((p[0] for p in all_pts)) / len(all_pts)
                            y = sum((p[1] for p in all_pts)) / len(all_pts)
                    coord_x = str(round(float(x), 6))
                    coord_y = str(round(float(y), 6))
                    lon_wgs = float(x) / 20037508.34 * 180
                    lat_wgs = math.degrees(2 * math.atan(math.exp(float(y) / 20037508.34 * math.pi)) - math.pi / 2)
                    _log_field_change('coord_x', '—', coord_x, 'геометрия НСПД')
                    _log_field_change('coord_y', '—', coord_y, 'геометрия НСПД')
                    logger.info(f'Координаты объекта: X={coord_x}, Y={coord_y}, lat={lat_wgs:.6f}, lon={lon_wgs:.6f}')
            except Exception as e:
                logger.debug(f'Ошибка преобразования координат: {e}')
    if lat_wgs is not None and lon_wgs is not None and (floors_str == '—' or year_str == '—'):
        logger.info(f'Запрос OSM для {lat_wgs:.6f}, {lon_wgs:.6f}')
        osm_data = _get_building_data_osm(lat_wgs, lon_wgs)
        if osm_data['levels'] and floors_str == '—':
            old_floors = floors_str
            floors_str = osm_data['levels']
            _log_field_change('Этажей', old_floors, floors_str, 'OSM building:levels')
        if osm_data['year'] and year_str == '—':
            old_year = year_str
            year_str = osm_data['year']
            _log_field_change('Дом год', old_year, year_str, 'OSM start_date/year_of_construction')
    cad_final = g('cad_number', 'cad_num', 'cn') if g('cad_number', 'cad_num', 'cn') != '—' else cadastral
    if cad_final != cadastral:
        _log_field_change('Кадастровый', cadastral, cad_final, 'атрибут НСПД cad_number/cad_num/cn')
    note = g('building_name', 'name') if g('building_name', 'name') != '—' else '—'
    if note != '—':
        _log_field_change('Примечание', '—', note, 'атрибут НСПД building_name/name')
    return {'Адрес': addr_parts['Адрес'], 'Город': addr_parts['Город'], 'Тип улицы': addr_parts['Тип улицы'], 'Улица': addr_parts['Улица'], 'Дом': addr_parts['Дом'], 'Квартира': addr_parts['Квартира'], 'Площ': area_str, 'Этаж': floor_str, 'Этажей': floors_str, 'ТипИм': tip_im, 'Собсв': sobsv, 'Ценакад': cenak_str, 'м2кад': m2kad_str, 'coord_x': coord_x, 'coord_y': coord_y, 'Кадастровый': cad_final, 'Дом год': year_str, 'Примечание': note, '_raw': result}
if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('cadastral')
    ap.add_argument('--json', action='store_true')
    args = ap.parse_args()
    cad = args.cadastral.strip()
    if not re.match('\\d{1,2}:\\d{1,2}:\\d+:\\d+', cad):
        print(f'❌ Некорректный кадастровый номер: {cad}')
        sys.exit(1)
    data = get_nspd_data(cad)
    if not data:
        print('❌ Объект не найден.')
        sys.exit(1)
    if args.json:
        print(json.dumps(data.get('_raw', {}).get('raw_json'), ensure_ascii=False, indent=2))
    else:
        for k, v in data.items():
            if k != '_raw':
                print(f'{k}: {v}')

