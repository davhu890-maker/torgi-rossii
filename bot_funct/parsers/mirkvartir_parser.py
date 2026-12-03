import logging
import re
import time
from collections import defaultdict
from typing import Optional, Any
from .base import new_stealth_page, valid_offer, safe_int, safe_float, safe_int, safe_float, floor_coef, floors_match, get_coords, wgs84_bbox
logger = logging.getLogger(__name__)

def parse_mirkvartir(ctx, url: str, lot: dict) -> list:
    results_raw = []
    page = new_stealth_page(ctx)
    try:
        target_floors = safe_int(lot.get('Этажей'))
        target_floor = safe_int(lot.get('Этаж'))
        target_area = safe_float(lot.get('Площ'))
        sw_lat, sw_lon, ne_lat, ne_lon = (None, None, None, None)
        m = re.search('bounds=([\\d.]+),([\\d.]+),([\\d.]+),([\\d.]+)', url)
        if m:
            sw_lat, sw_lon, ne_lat, ne_lon = map(float, m.groups())
        else:
            coords = get_coords(lot)
            if coords:
                lat, lon = coords
                sw_lat, sw_lon, ne_lat, ne_lon = wgs84_bbox(lat, lon, 600)
        if not sw_lat:
            logger.warning('МирКвартир: не удалось определить координаты для POST запроса')
            return []
        ltLat = ne_lat
        ltLon = sw_lon
        rbLat = sw_lat
        rbLon = ne_lon
        city_name = (lot.get('Город') or 'Ростов-на-Дону').strip()
        payload = {'routeQuery': {'p': 1, 'pp': 100, 'types': '1,2', 'ltLat': ltLat, 'ltLon': ltLon, 'rbLat': rbLat, 'rbLon': rbLon, 'mapZoom': 15, 'subwayDistanceType': 1, 'template': 1, 'site': 0, 'activeProperties': ['Template', 'Types', 'SubwayDistanceType']}, 'searchText': f'{city_name}, '}
        logger.info('МирКвартир API: Инициализация запроса для координат (%f, %f)', ltLat, ltLon)
        page.goto('https://www.mirkvartir.ru/', timeout=20000, wait_until='domcontentloaded')
        time.sleep(1)
        response_data = page.evaluate("async (args) => {\n            const response = await fetch('https://www.mirkvartir.ru/estateofferslisting/getoffers', {\n                method: 'POST',\n                headers: {\n                    'Content-Type': 'application/json',\n                    'Accept': 'application/json'\n                },\n                body: JSON.stringify(args.payload)\n            });\n            return response.json();\n        }", {'payload': payload})
        html_content = _extract_html_from_json(response_data)
        if html_content:
            logger.info('МирКвартир API: Обнаружен HTML-контент в ответе, парсим через BS4...')
            from bs4 import BeautifulSoup
            soup = BeautifulSoup(html_content, 'html.parser')
            cards = _find_cards(soup)
            for card in cards:
                offer = _parse_card_raw(card)
                if offer:
                    results_raw.append(offer)
        offers_list = _extract_offers_list_from_json(response_data)
        if offers_list and isinstance(offers_list, list):
            logger.info('МирКвартир API: Обнаружен структурированный список аналогов (%d шт.)', len(offers_list))
            for item in offers_list:
                if isinstance(item, dict):
                    offer = _parse_json_offer_raw(item)
                    if offer:
                        results_raw.append(offer)
        if not results_raw:
            results_raw = _regex_fallback_raw(str(response_data))
        logger.info('МирКвартир: собрано сырых аналогов=%d', len(results_raw))
        filtered = _apply_filters(results_raw, target_area=target_area, target_floor=target_floor, target_floors=target_floors, label='МирКвартир')
        if filtered:
            grouped = defaultdict(list)
            for o in filtered:
                addr_str = o.get('address') or lot.get('Адрес') or ''
                street_m = re.search('((?:ул\\.|улица|пер\\.|переулок|просп\\.|проспект|бульвар|блвд|наб\\.|набережная|шоссе|тракт|проезд)\\s+[А-Яа-я0-9\\s\\-ё]+)', addr_str, re.IGNORECASE)
                street = street_m.group(1).strip() if street_m else addr_str.split(',')[-2].strip() if len(addr_str.split(',')) > 1 else addr_str.strip() or 'Неизвестная улица'
                floors = o.get('floors', 0) or 'не указана'
                grouped[street, floors].append(o)
            logger.info('📊 Промежуточные результаты МирКвартир (отобранные аналоги по улицам):')
            for (street, floors), items in grouped.items():
                avg_m2 = sum((o.get('price_m2_adj', 0) for o in items)) / len(items)
                logger.info('   ├─ %s, %s эт., лотов: %d, ср. цена: %.0f ₽/м²', street, f'{floors}' if isinstance(floors, int) else floors, len(items), avg_m2)
        else:
            logger.info('📊 Промежуточные результаты МирКвартир: отобранные аналоги отсутствуют')
        return filtered
    except Exception as e:
        logger.warning('МирКвартир ошибка: %s', e)
        return []
    finally:
        page.close()

def _parse_json_offer_raw(item: dict) -> Optional[dict]:
    try:
        price = 0
        for k in ['price', 'cost', 'priceRaw', 'value']:
            if k in item and isinstance(item[k], (int, float)):
                price = int(item[k])
                break
        if not price and 'price' in item and isinstance(item['price'], dict):
            p_obj = item['price']
            for k in ['value', 'amount', 'price']:
                if k in p_obj and isinstance(p_obj[k], (int, float)):
                    price = int(p_obj[k])
                    break
        area = 0.0
        for k in ['area', 'space', 'totalArea', 'square', 'size']:
            if k in item and item[k]:
                area = float(str(item[k]).replace(',', '.'))
                break
        if price <= 0 or area <= 0:
            return None
        floor = int(item.get('floor') or item.get('floorNumber') or 0)
        floors = int(item.get('floors') or item.get('floorsCount') or item.get('floorsTotal') or 0)
        address = ''
        for k in ['address', 'fullAddress', 'location', 'humanAddress']:
            if k in item:
                addr = item[k]
                if isinstance(addr, str):
                    address = addr
                    break
                elif isinstance(addr, dict):
                    address = addr.get('full', '') or addr.get('address', '')
                    if address:
                        break
        if not valid_offer(price, area):
            return None
        return {'price': price, 'area': area, 'floor': floor, 'floors': floors, 'address': address}
    except Exception:
        return None

def _parse_card_raw(card) -> Optional[dict]:
    try:
        card_text = card.get_text(' ', strip=True)
        price = 0
        for tag in card.find_all(['span', 'div', 'p', 'strong']):
            txt = tag.get_text(strip=True)
            cls = ' '.join(tag.get('class', []))
            if any((x in cls.lower() for x in ('price', 'cost', 'цена'))):
                m = re.search('([\\d\\s ]{4,12})\\s*(?:₽|руб)', txt)
                if m:
                    price = int(re.sub('\\D', '', m.group(1)) or 0)
                    break
        if not price:
            m = re.search('([\\d\\s ]{6,12})\\s*(?:₽|руб)', card_text)
            if m:
                price = int(re.sub('\\D', '', m.group(1)) or 0)
        if price <= 0:
            return None
        m = re.search('([\\d]+[.,]?\\d*)\\s*м[²²2]', card_text)
        if not m:
            return None
        area = float(m.group(1).replace(',', '.'))
        if area <= 0:
            return None
        floor, floors = (0, 0)
        fm = re.search('(\\d+)\\s*/\\s*(\\d+)\\s*эт', card_text)
        if not fm:
            fm = re.search('этаж\\s+(\\d+)\\s+из\\s+(\\d+)', card_text, re.IGNORECASE)
        if fm:
            floor = int(fm.group(1))
            floors = int(fm.group(2))
        address = ''
        addr_tag = card.find('div', class_=re.compile('(address|location|addr)', re.I))
        if addr_tag:
            address = addr_tag.get_text(strip=True)
        else:
            lines = card_text.split('\n')
            for line in lines:
                if re.search('(ул\\.|улица|просп\\.|бульвар|наб\\.|шоссе)', line, re.I):
                    address = line.strip()
                    break
        if not valid_offer(price, area):
            return None
        return {'price': price, 'area': area, 'floor': floor, 'floors': floors, 'address': address}
    except Exception:
        return None

def _regex_fallback_raw(html: str) -> list:
    results = []
    prices_raw, areas_raw = ([], [])
    for m in re.finditer('([\\d\\s ]{5,12})\\s*(?:₽|руб\\.?)', html):
        try:
            p = int(re.sub('\\D', '', m.group(1)))
            if 500000 < p < 100000000:
                prices_raw.append(p)
        except ValueError:
            pass
    for m in re.finditer('([\\d]+[.,]?\\d*)\\s*м[²2]', html):
        try:
            a = float(m.group(1).replace(',', '.'))
            if 15 < a < 400:
                areas_raw.append(a)
        except ValueError:
            pass
    for p, a in zip(prices_raw[:25], areas_raw[:25]):
        if valid_offer(p, a):
            results.append({'price': p, 'area': a, 'floor': 0, 'floors': 0, 'address': ''})
    return results

def _apply_filters(raw_offers: list, target_area: float, target_floor: int, target_floors: int, label: str='МирКвартир') -> list:
    out = []
    for o in raw_offers:
        o_area = o.get('area', 0) or target_area
        o_floors = o.get('floors', 0)
        o_floor = o.get('floor', 0)
        if o.get('price', 0) <= 0 or o_area <= 0:
            logger.debug('[%s] SKIP: нет цены или площади', label)
            continue
        price_m2 = round(o['price'] / o_area)
        eff_floors = o_floors
        if not floors_match(eff_floors, target_floors):
            logger.debug('[%s] SKIP этажность: %d эт vs цель %d | %.1fм² %.0f ₽/м²', label, eff_floors, target_floors, o_area, price_m2)
            continue
        k_area = 1.0
        if target_area > 0 and o_area > 0 and (abs(o_area - target_area) > 5):
            if o_area < target_area:
                k_area = 1 + (target_area - o_area) / target_area * 0.15
            else:
                k_area = 1 - (o_area - target_area) / o_area * 0.1
            k_area = max(0.85, min(1.15, k_area))
        k_floor = 1.0
        if o_floor > 0 and target_floor > 0 and (o_floors > 0):
            k_floor = floor_coef(target_floor, o_floors) / floor_coef(o_floor, o_floors)
            k_floor = max(0.88, min(1.12, k_floor))
        k_total = round(k_area * k_floor, 3)
        adj = round(price_m2 * k_total)
        o['price_m2'] = price_m2
        o['price_m2_adj'] = adj
        o['k_area'] = round(k_area, 3)
        o['k_floor'] = round(k_floor, 3)
        o['k_total'] = k_total
        logger.debug('[%s] OK: %.1fм² | %.0f → %.0f ₽/м² (k=%.3f)', label, o_area, price_m2, adj, k_total)
        out.append(o)
    return out

def _extract_html_from_json(data: Any) -> str:
    if isinstance(data, str):
        if '<div' in data or 'class=' in data or 'offer' in data:
            return data
        return ''
    if isinstance(data, dict):
        for key in ['html', 'text', 'content', 'markup', 'offersHtml']:
            if key in data and isinstance(data[key], str):
                return data[key]
        for val in data.values():
            html = _extract_html_from_json(val)
            if html:
                return html
    return ''

def _extract_offers_list_from_json(data: Any) -> list:
    if isinstance(data, dict):
        for key in ['offers', 'items', 'estateOffers', 'listing']:
            if key in data and isinstance(data[key], list):
                return data[key]
        for val in data.values():
            res = _extract_offers_list_from_json(val)
            if res:
                return res
    elif isinstance(data, list):
        return data
    return []

def _find_cards(soup) -> list:
    cards = soup.find_all('div', {'class': lambda c: c and any((x in ' '.join(c) for x in ('offer-card', 'offers-list__item', 'object-item', 'realty-item', 'catalog-item', 'card-item', 'flat-item')))})
    if not cards:
        cards = soup.find_all(attrs={'data-id': True})
    return cards

def safe_int(val) -> int:
    try:
        return int(float(str(val or '0').replace(',', '.').replace(' ', '').replace('\xa0', '')))
    except (ValueError, TypeError):
        return 0

def safe_float(val) -> float:
    try:
        return float(str(val or '0').replace(',', '.').replace(' ', '').replace('\xa0', ''))
    except (ValueError, TypeError):
        return 0.0

