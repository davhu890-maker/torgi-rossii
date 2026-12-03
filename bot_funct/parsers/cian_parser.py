import logging
import re
import time
import random
from typing import Optional
from collections import defaultdict
from .base import new_stealth_page, valid_offer, safe_int, safe_float, safe_int, safe_float, extract_offers_json, floor_coef, floors_match
from .url_builders import cian_url
logger = logging.getLogger(__name__)
_CAPTCHA_URL_MARKERS = ('cian-captcha', '/cian-captcha/')
_CAPTCHA_PAGE_MARKERS = ('captcha-container', 'smart-captcha', 'SmartCaptcha', 'Я не робот', 'checkbox-iframe')
_MAX_CAPTCHA_ATTEMPTS = 3

def parse_cian(ctx, url: str, lot: dict) -> list:
    results = []
    page = new_stealth_page(ctx)
    try:
        target_floors = safe_int(lot.get('Этажей'))
        target_floor = safe_int(lot.get('Этаж'))
        target_area = safe_float(lot.get('Площ'))

        def on_response(resp):
            if resp.status != 200:
                return
            u = resp.url
            if 'cian.ru' in u and any((k in u for k in ('offer-list', 'search', 'flat-list', 'search-offers', 'catalog'))):
                try:
                    extract_offers_json(resp.json(), results)
                except Exception:
                    pass
        page.on('response', on_response)
        page.goto(url, timeout=25000, wait_until='domcontentloaded')
        page = _resolve_captcha_if_needed(page, ctx, url)
        try:
            page.wait_for_selector('[data-name="CardComponent"], article, [class*="card"]', timeout=12000)
        except Exception:
            pass
        page.evaluate('window.scrollTo(0, document.body.scrollHeight / 2)')
        time.sleep(2)
        page.evaluate('window.scrollTo(0, document.body.scrollHeight)')
        time.sleep(1)
        if not results:
            results.extend(_parse_cian_dom(page))
        filtered = _apply_floor_filter(results, target_floors, target_floor)
        logger.info('ЦИАН: всего=%d, прошло фильтр=%d', len(results), len(filtered))
        if len(filtered) < 5:
            filtered = _extend_bbox(ctx, lot, filtered, target_floors, target_floor)
        if filtered:
            grouped = defaultdict(list)
            for o in filtered:
                addr_str = o.get('address') or lot.get('Адрес') or ''
                street_m = re.search('((?:ул\\.|улица|пер\\.|переулок|просп\\.|проспект|бульвар|блвд|наб\\.|набережная|шоссе|тракт|проезд)\\s+[А-Яа-я0-9\\s\\-ё]+)', addr_str, re.IGNORECASE)
                street = street_m.group(1).strip() if street_m else addr_str.split(',')[-2].strip() if len(addr_str.split(',')) > 1 else addr_str.strip() or 'Неизвестная улица'
                floors = o.get('floors', 0) or 'не указана'
                grouped[street, floors].append(o)
            logger.info('📊 Промежуточные результаты ЦИАН (отобранные аналоги по улицам):')
            for (street, floors), items in grouped.items():
                avg_m2 = sum((o.get('price_m2_adj', 0) for o in items)) / len(items)
                logger.info('   ├─ %s, %s эт., лотов: %d, ср. цена: %.0f ₽/м²', street, f'{floors}' if isinstance(floors, int) else floors, len(items), avg_m2)
        else:
            logger.info('📊 Промежуточные результаты ЦИАН: отобранные аналоги отсутствуют')
        return filtered
    except Exception as e:
        logger.warning('ЦИАН ошибка: %s', e)
        return []
    finally:
        try:
            page.close()
        except Exception:
            pass

def _is_captcha_page(page) -> bool:
    current_url = page.url
    if any((m in current_url for m in _CAPTCHA_URL_MARKERS)):
        return True
    try:
        html = page.content()
        return any((m in html for m in _CAPTCHA_PAGE_MARKERS))
    except Exception:
        return False

def _resolve_captcha_if_needed(page, ctx, original_url: str):
    for attempt in range(1, _MAX_CAPTCHA_ATTEMPTS + 1):
        if not _is_captcha_page(page):
            return page
        logger.warning('ЦИАН: обнаружена капча (попытка %d/%d) — URL: %s', attempt, _MAX_CAPTCHA_ATTEMPTS, page.url)
        solved = _click_captcha_checkbox(page)
        if solved:
            try:
                page.wait_for_url(lambda u: 'cian-captcha' not in u, timeout=15000)
                logger.info('ЦИАН: капча пройдена, URL: %s', page.url)
                time.sleep(2)
                return page
            except Exception:
                logger.warning('ЦИАН: редиректа после капчи не было')
        try:
            overlay = page.locator('[data-testid="advanced-container"].SmartCaptcha-Overlay_visible')
            if overlay.count() > 0:
                logger.warning('ЦИАН: появилась расширенная задача капчи — пропускаем попытку %d', attempt)
                time.sleep(3)
                continue
        except Exception:
            pass
        time.sleep(3)
    if _is_captcha_page(page):
        logger.error('ЦИАН: капча не пройдена после %d попыток, пробуем прямой переход на целевой URL', _MAX_CAPTCHA_ATTEMPTS)
        try:
            page.goto(original_url, timeout=20000, wait_until='domcontentloaded')
            time.sleep(2)
        except Exception as e:
            logger.error('ЦИАН: прямой переход не удался: %s', e)
    return page

def _click_captcha_checkbox(page) -> bool:
    try:
        page.wait_for_selector('#captcha-container, .smart-captcha, [data-testid="smartCaptcha-container"]', timeout=10000)
        logger.info('ЦИАН: контейнер капчи найден')
    except Exception:
        logger.warning('ЦИАН: контейнер капчи не найден')
        return False
    try:
        checkbox_frame = page.frame_locator('iframe[data-testid="checkbox-iframe"], iframe[title="SmartCaptcha checkbox"]')
        btn = checkbox_frame.locator('#js-button, .CheckboxCaptcha-Button')
        btn.wait_for(timeout=8000)
        _human_move_and_click(page, checkbox_frame, btn)
        logger.info('ЦИАН: кликнул чекбокс капчи (frame_locator)')
        time.sleep(2)
        return True
    except Exception as e:
        logger.warning('ЦИАН: frame_locator метод не сработал: %s', e)
    try:
        checkbox_frame_obj = None
        for frame in page.frames():
            frame_url = frame.url or ''
            if 'checkbox' in frame_url or 'SmartCaptcha' in (frame.name or ''):
                checkbox_frame_obj = frame
                break
            try:
                if frame.locator('#js-button').count() > 0:
                    checkbox_frame_obj = frame
                    break
            except Exception:
                continue
        if checkbox_frame_obj:
            btn = checkbox_frame_obj.locator('#js-button, .CheckboxCaptcha-Button')
            btn.click(delay=random.randint(80, 160))
            logger.info('ЦИАН: кликнул чекбокс через page.frames()')
            time.sleep(2)
            return True
    except Exception as e:
        logger.warning('ЦИАН: page.frames() метод не сработал: %s', e)
    try:
        for frame in page.frames():
            try:
                if frame.locator('#js-button').count() > 0:
                    frame.evaluate("document.documentElement.click(); window.parent.postMessage(JSON.stringify({methodCall:'start'}), '*');")
                    logger.info('ЦИАН: отправил postMessage start в checkbox iframe')
                    time.sleep(2)
                    return True
            except Exception:
                continue
    except Exception as e:
        logger.warning('ЦИАН: postMessage метод не сработал: %s', e)
    return False

def _human_move_and_click(page, frame_locator, btn_locator):
    try:
        bbox = btn_locator.bounding_box()
        if bbox:
            cx = bbox['x'] + bbox['width'] / 2
            cy = bbox['y'] + bbox['height'] / 2
            start_x = random.randint(200, 800)
            start_y = random.randint(200, 600)
            page.mouse.move(start_x, start_y)
            time.sleep(random.uniform(0.1, 0.3))
            mid_x = (start_x + cx) / 2 + random.randint(-20, 20)
            mid_y = (start_y + cy) / 2 + random.randint(-20, 20)
            page.mouse.move(mid_x, mid_y)
            time.sleep(random.uniform(0.05, 0.15))
            target_x = cx + random.uniform(-3, 3)
            target_y = cy + random.uniform(-3, 3)
            page.mouse.move(target_x, target_y)
            time.sleep(random.uniform(0.1, 0.25))
            page.mouse.down()
            time.sleep(random.uniform(0.08, 0.18))
            page.mouse.up()
            logger.debug('ЦИАН: human click на (%.0f, %.0f)', target_x, target_y)
            return
    except Exception as e:
        logger.debug('ЦИАН: human move не удалось: %s, используем обычный клик', e)
    btn_locator.click(delay=random.randint(80, 180))

def _parse_cian_dom(page) -> list:
    from bs4 import BeautifulSoup
    results = []
    html = page.content()
    soup = BeautifulSoup(html, 'lxml')
    cards = soup.find_all(attrs={'data-name': 'CardComponent'})
    if not cards:
        cards = soup.find_all('article') + soup.find_all(attrs={'class': lambda c: c and 'card' in str(c).lower()})
    for card in cards:
        try:
            price_tag = card.find(attrs={'data-mark': 'MainPrice'})
            if not price_tag:
                continue
            price = int(re.sub('[^\\d]', '', price_tag.get_text(strip=True)))
            title_tag = card.find(attrs={'data-mark': 'OfferTitle'})
            if not title_tag:
                continue
            title_text = title_tag.get_text(strip=True)
            area_m = re.search('([\\d]+[.,]?\\d*)\\s*м²', title_text)
            if not area_m:
                continue
            area = float(area_m.group(1).replace(',', '.'))
            floor_m = re.search('(\\d+)\\s*/\\s*(\\d+)\\s*этаж', title_text)
            floor = int(floor_m.group(1)) if floor_m else 0
            floors = int(floor_m.group(2)) if floor_m else 0
            ppm_tag = card.find(attrs={'data-mark': 'PriceInfo'})
            if ppm_tag:
                ppm_text = ppm_tag.get_text(strip=True)
                price_m2 = int(re.sub('[^\\d]', '', ppm_text)) if re.search('\\d', ppm_text) else 0
            else:
                price_m2 = round(price / area) if area > 0 else 0
            address_tag = card.find(attrs={'data-name': 'AddressLabel'}) or card.find(attrs={'data-name': 'Geo'})
            address = address_tag.get_text(strip=True) if address_tag else ''
            if not valid_offer(price, area):
                continue
            results.append({'price': price, 'area': area, 'price_m2': price_m2, 'floors': floors, 'floor': floor, 'address': address})
        except (ValueError, AttributeError, IndexError) as e:
            logger.debug('ЦИАН DOM ошибка карточки: %s', e)
            continue
    if results:
        logger.info('ЦИАН HTML fallback: найдено %d предложений', len(results))
    return results

def _apply_floor_filter(offers: list, target_floors: int, target_floor: int) -> list:
    filtered = []
    for o in offers:
        o_floors = o.get('floors', 0)
        o_floor = o.get('floor', 0)
        o_area = o.get('area', 0)
        o_pm2 = o.get('price_m2', 0)
        if not floors_match(o_floors, target_floors):
            logger.debug('[ЦИАН] SKIP этажность: аналог %d эт, цель %d эт | %.1fм² %.0f ₽/м²', o_floors, target_floors, o_area, o_pm2)
            continue
        if o_floor > 0 and target_floor > 0 and (o_floors > 0):
            k_src = floor_coef(o_floor, o_floors)
            k_dst = floor_coef(target_floor, target_floors if target_floors else o_floors)
            adj = round(o_pm2 * k_dst / k_src)
            o['price_m2_adj'] = adj
            o['floor_coef'] = round(k_dst / k_src, 3)
            logger.debug('[ЦИАН] OK: %.1fм² %.0f → %.0f ₽/м² (эт %d/%d → %d/%d, k=%.3f)', o_area, o_pm2, adj, o_floor, o_floors, target_floor, target_floors if target_floors else o_floors, k_dst / k_src)
        else:
            o['price_m2_adj'] = o_pm2
            o['floor_coef'] = 1.0
            logger.debug('[ЦИАН] OK: %.1fм² %.0f ₽/м²', o_area, o_pm2)
        filtered.append(o)
    return filtered

def _extend_bbox(ctx, lot: dict, current: list, target_floors: int, target_floor: int) -> list:
    from .base import get_city_cfg
    logger.info('ЦИАН: мало аналогов (%d), расширяем bbox до 800м', len(current))
    city = (lot.get('Город') or '').strip()
    cfg = get_city_cfg(city)
    url2 = cian_url(lot, cfg, radius_m=800)
    extra = []
    page2 = new_stealth_page(ctx)
    try:

        def on_resp(r):
            if r.status == 200 and 'cian.ru' in r.url and any((k in r.url for k in ('offer-list', 'search', 'flat-list'))):
                try:
                    extract_offers_json(r.json(), extra)
                except Exception:
                    pass
        page2.on('response', on_resp)
        page2.goto(url2, timeout=20000, wait_until='domcontentloaded')
        page2 = _resolve_captcha_if_needed(page2, ctx, url2)
        time.sleep(2)
    except Exception:
        pass
    finally:
        try:
            page2.close()
        except Exception:
            pass
    existing_keys = {(o.get('area'), o.get('price_m2')) for o in current}
    added = 0
    for o in extra:
        key = (o.get('area'), o.get('price_m2'))
        if key not in existing_keys and floors_match(o.get('floors', 0), target_floors):
            o['price_m2_adj'] = o['price_m2']
            o['floor_coef'] = 1.0
            o['note'] = 'расш. радиус'
            current.append(o)
            existing_keys.add(key)
            added += 1
    logger.info('ЦИАН расш. bbox: добавлено %d, итого %d аналогов', added, len(current))
    return current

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

