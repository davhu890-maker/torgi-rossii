import logging
import re
import time
from collections import defaultdict
from typing import Optional
from urllib.parse import urlencode
from .base import new_stealth_page, valid_offer, safe_int, safe_float, safe_int, safe_float, floor_coef, floors_match, get_coords, wgs84_bbox
logger = logging.getLogger(__name__)
_SUBDOMAIN_MAP = {'ростов-на-дону': 'rnd', 'москва': 'www', 'краснодар': 'krd', 'санкт-петербург': 'spb', 'новосибирск': 'nsk', 'екатеринбург': 'ekb', 'казань': 'kzn', 'нижний новгород': 'nn', 'воронеж': 'vrn', 'волгоград': 'vlg', 'сочи': 'sochi'}
_DEFAULT_SUBDOMAIN = 'rnd'

def _get_subdomain(city: str) -> str:
    return _SUBDOMAIN_MAP.get(city.lower().strip(), _DEFAULT_SUBDOMAIN)

def move_url(lot: dict, radius_m: int=600) -> Optional[str]:
    coords = get_coords(lot)
    if not coords:
        return None
    lat, lon = coords
    sw_lat, sw_lon, ne_lat, ne_lon = wgs84_bbox(lat, lon, radius_m)
    city = (lot.get('Город') or 'Ростов-на-Дону').strip()
    sub = _get_subdomain(city)
    params = {'map_center': f'{lat},{lon}', 'zoom': 17, 'coords[0][y]': f'{ne_lat:.15f}', 'coords[0][x]': f'{sw_lon:.15f}', 'coords[1][y]': f'{sw_lat:.15f}', 'coords[1][x]': f'{ne_lon:.15f}', 'excludeCoords[0][y]': 0, 'excludeCoords[0][x]': 0, 'excludeCoords[1][y]': 0, 'excludeCoords[1][x]': 0}
    return f'https://{sub}.move.ru/kvartiry/?{urlencode(params)}'

def parse_move(ctx, url: str, lot: dict) -> list:
    logger.info('script Move: %s', url)
    raw_offers = []
    page = new_stealth_page(ctx)
    try:
        target_area = safe_float(lot.get('Площ'))
        target_floors = safe_int(lot.get('Этажей'))
        target_floor = safe_int(lot.get('Этаж'))
        xhr_results = []

        def on_response(resp):
            if resp.status != 200:
                return
            u = resp.url
            if 'move.ru' not in u:
                return
            if any((k in u for k in ('/api/', '/search', '/offers', '/objects', 'getObjects'))):
                try:
                    data = resp.json()
                    _extract_from_json(data, xhr_results)
                    if xhr_results:
                        logger.debug('Move XHR: перехвачено %d офферов из %s', len(xhr_results), u)
                except Exception:
                    pass
        page.on('response', on_response)
        page.goto(url, timeout=30000, wait_until='domcontentloaded')
        try:
            page.wait_for_selector("[class*='offer'], [class*='card'], [class*='item'], [data-id], [class*='listing'], [class*='ObjectCard']", timeout=15000)
        except Exception:
            pass
        page.evaluate('window.scrollTo(0, document.body.scrollHeight / 2)')
        time.sleep(1.5)
        page.evaluate('window.scrollTo(0, document.body.scrollHeight)')
        time.sleep(2)
        html = page.content()
        if xhr_results:
            raw_offers.extend(xhr_results)
            logger.info('Move.ru XHR: %d офферов', len(xhr_results))
        if not raw_offers:
            dom_results = _parse_dom(page, html)
            if dom_results:
                raw_offers.extend(dom_results)
                logger.info('Move DOM: %d офферов', len(dom_results))
        if not raw_offers:
            regex_results = _regex_fallback(html)
            if regex_results:
                raw_offers.extend(regex_results)
                logger.info('Move regex fallback: %d офферов', len(regex_results))
        logger.info('Move: собрано сырых аналогов=%d', len(raw_offers))
        filtered = _apply_filters(raw_offers, target_area=target_area, target_floor=target_floor, target_floors=target_floors, label='Move')
        logger.info('Move: после фильтрации=%d', len(filtered))
        if filtered:
            grouped = defaultdict(list)
            for o in filtered:
                addr_str = o.get('address') or lot.get('Адрес') or ''
                street_m = re.search('((?:ул\\.|улица|пер\\.|переулок|просп\\.|проспект|бульвар|блвд|наб\\.|набережная|шоссе|тракт|проезд)\\s+[А-Яа-я0-9\\s\\-ё]+)', addr_str, re.IGNORECASE)
                street = street_m.group(1).strip() if street_m else addr_str.split(',')[-2].strip() if len(addr_str.split(',')) > 1 else addr_str.strip() or 'Неизвестная улица'
                floors = o.get('floors', 0) or 'не указана'
                grouped[street, floors].append(o)
            logger.info('📊 Промежуточные результаты Move (отобранные аналоги по улицам):')
            for (street, floors), items in grouped.items():
                avg_m2 = sum((o.get('price_m2_adj', 0) for o in items)) / len(items)
                logger.info('   ├─ %s, %s эт., лотов: %d, ср. цена: %.0f ₽/м²', street, f'{floors}' if isinstance(floors, int) else floors, len(items), avg_m2)
        else:
            logger.info('📊 Промежуточные результаты Move: отобранные аналоги отсутствуют')
        return filtered
    except Exception as e:
        logger.warning('Move ошибка: %s', e)
        import traceback
        logger.debug(traceback.format_exc())
        return []
    finally:
        try:
            page.close()
        except Exception:
            pass

def _extract_from_json(data, results: list, depth: int=0):
    if depth > 10:
        return
    if isinstance(data, dict):
        price = _get_val(data, 'price', 'price_rub', 'cost', 'priceRub', 'sell_price')
        area = _get_val(data, 'area', 'total_area', 'totalArea', 'square', 'area_total')
        if price and area:
            try:
                p = int(float(str(price).replace(' ', '').replace(',', '.')))
                a = float(str(area).replace(',', '.'))
                if valid_offer(p, a):
                    floor = safe_int(_get_val(data, 'floor', 'floor_number', 'floorNumber'))
                    floors = safe_int(_get_val(data, 'floors', 'floors_count', 'floorsCount', 'total_floors', 'totalFloors', 'house_floors'))
                    address = _extract_address_from_json(data)
                    pm2 = round(p / a) if a > 0 else 0
                    results.append({'price': p, 'area': a, 'price_m2': pm2, 'floor': floor, 'floors': floors, 'address': address})
                    return
            except (ValueError, TypeError):
                pass
        for container_key in ('objects', 'items', 'offers', 'data', 'result', 'results', 'list', 'listings', 'catalog'):
            if container_key in data:
                _extract_from_json(data[container_key], results, depth + 1)
        for v in data.values():
            if isinstance(v, (dict, list)):
                _extract_from_json(v, results, depth + 1)
    elif isinstance(data, list):
        for item in data:
            _extract_from_json(item, results, depth + 1)

def _extract_address_from_json(obj: dict) -> str:
    for key in ('address', 'full_address', 'human_address', 'location', 'address_str'):
        val = obj.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
        if isinstance(val, dict):
            addr = val.get('full') or val.get('address') or val.get('name')
            if addr:
                return addr.strip()
    return ''

def _get_val(d: dict, *keys):
    for k in keys:
        v = d.get(k)
        if v not in (None, '', 0, '0'):
            return v
    return None

def _parse_dom(page, html: str) -> list:
    results = []
    try:
        selectors = ["[class*='ObjectCard']", "[class*='offer-card']", "[class*='OfferCard']", "[class*='object-item']", "[class*='realty-item']", '[data-id]', "article[class*='card']"]
        items = []
        for sel in selectors:
            found = page.locator(sel).all()
            if found:
                items = found
                logger.debug("Move DOM: селектор '%s' → %d элементов", sel, len(found))
                break
        for item in items[:50]:
            try:
                item_html = item.inner_html()
                offer = _parse_card_html(item_html)
                if offer:
                    results.append(offer)
            except Exception as e:
                logger.debug('Move DOM item ошибка: %s', e)
    except Exception as e:
        logger.warning('Move DOM Playwright ошибка: %s', e)
    if not results:
        results.extend(_parse_dom_bs4(html))
    return results

def _parse_card_html(card_html: str) -> Optional[dict]:
    try:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(card_html, 'html.parser')
        text = soup.get_text(' ', strip=True)
        price = 0
        price_patterns = ['([\\d\\s\\xa0]{5,15})\\s*(?:₽|руб\\.?)', 'price[\\"\']?\\s*[:=]\\s*[\\"\']?([\\d]+)']
        for pat in price_patterns:
            m = re.search(pat, text)
            if m:
                raw = re.sub('\\D', '', m.group(1))
                if raw:
                    price = int(raw)
                    break
        if not price:
            for tag in soup.find_all(attrs={'data-price': True}):
                try:
                    price = int(re.sub('\\D', '', tag['data-price']))
                    break
                except (ValueError, TypeError):
                    pass
        if price <= 0:
            return None
        area = 0.0
        m = re.search('([\\d]+[.,]?\\d*)\\s*м[²2²]', text)
        if m:
            area = float(m.group(1).replace(',', '.'))
        if area <= 0:
            return None
        floor, floors = (0, 0)
        m = re.search('(\\d+)\\s*/\\s*(\\d+)\\s*эт', text)
        if not m:
            m = re.search('(\\d+)\\s*из\\s*(\\d+)', text)
        if m:
            floor = int(m.group(1))
            floors = int(m.group(2))
        address = ''
        addr_el = soup.find(class_=re.compile('(address|location|addr)', re.I))
        if addr_el:
            address = addr_el.get_text(strip=True)
        else:
            street_match = re.search('((?:ул\\.|улица|пер\\.|переулок|просп\\.|проспект|бульвар|наб\\.|набережная|шоссе|тракт)\\s+[А-Яа-я0-9\\s\\-\\.\\,]+)', text, re.IGNORECASE)
            if street_match:
                address = street_match.group(1).strip()
        if not valid_offer(price, area):
            return None
        return {'price': price, 'area': area, 'price_m2': round(price / area), 'floor': floor, 'floors': floors, 'address': address}
    except Exception:
        return None

def _parse_dom_bs4(html: str) -> list:
    from bs4 import BeautifulSoup
    results = []
    try:
        soup = BeautifulSoup(html, 'html.parser')
        cards = []
        for sel in [{'class': lambda c: c and any((x in ' '.join(c) for x in ('ObjectCard', 'offer-card', 'OfferCard', 'object-item', 'realty-item', 'catalog-item', 'flat-item')))}]:
            cards = soup.find_all('div', sel)
            if cards:
                break
        if not cards:
            cards = soup.find_all('article')
        for card in cards:
            offer = _parse_card_html(str(card))
            if offer:
                results.append(offer)
        logger.debug('Move BS4: распарсено %d карточек из %d', len(results), len(cards))
    except Exception as e:
        logger.warning('Move BS4 ошибка: %s', e)
    return results

def _regex_fallback(html: str) -> list:
    results = []
    prices, areas, addresses = ([], [], [])
    for m in re.finditer('([\\d][\\d\\s\\xa0]{3,11}[\\d])\\s*(?:₽|руб\\.?)', html):
        try:
            p = int(re.sub('\\D', '', m.group(1)))
            if 300000 < p < 150000000:
                prices.append(p)
        except ValueError:
            pass
    for m in re.finditer('([\\d]+[.,]?\\d*)\\s*м[²2²]', html):
        try:
            a = float(m.group(1).replace(',', '.'))
            if 10 < a < 500:
                areas.append(a)
        except ValueError:
            pass
    address_matches = re.findall('((?:ул\\.|улица|пер\\.|переулок|просп\\.|проспект|бульвар|наб\\.|набережная|шоссе|тракт)\\s+[А-Яа-я0-9\\s\\-\\.\\,]+)', html, re.IGNORECASE)
    addresses = [a.strip() for a in address_matches if a.strip()]
    for i, (p, a) in enumerate(zip(prices[:25], areas[:25])):
        if valid_offer(p, a):
            addr = addresses[i] if i < len(addresses) else ''
            results.append({'price': p, 'area': a, 'price_m2': round(p / a), 'floor': 0, 'floors': 0, 'address': addr})
    return results

def _apply_filters(raw_offers: list, target_area: float, target_floor: int, target_floors: int, label: str='Move') -> list:
    out = []
    for o in raw_offers:
        o_area = o.get('area', 0) or target_area
        o_floors = o.get('floors', 0)
        o_floor = o.get('floor', 0)
        if 'address' not in o:
            o['address'] = ''
        if o.get('price', 0) <= 0 or o_area <= 0:
            logger.debug('[%s] SKIP: нет цены или площади', label)
            continue
        price_m2 = round(o['price'] / o_area)
        o['price_m2'] = price_m2
        if not floors_match(o_floors, target_floors):
            logger.debug('[%s] SKIP этажность: %d эт vs цель %d | %.1fм² %.0f ₽/м²', label, o_floors, target_floors, o_area, price_m2)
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
        o['price_m2_adj'] = adj
        o['k_area'] = round(k_area, 3)
        o['k_floor'] = round(k_floor, 3)
        o['k_total'] = k_total
        logger.debug('[%s] OK: %.1fм² | %.0f → %.0f ₽/м² (k=%.3f)', label, o_area, price_m2, adj, k_total)
        out.append(o)
    return out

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

