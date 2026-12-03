from __future__ import annotations
import json
import logging
import re
import time
from collections import defaultdict
from statistics import mean, median
from typing import Optional
from .base import extract_offers_json, floors_match, new_stealth_page, valid_offer, safe_int, safe_float

logger = logging.getLogger(__name__)

def parse_avito(ctx, url: str, lot: dict) -> tuple:
    logger.info('script Авито:  %s', url)
    results: list = []
    avito_pm2 = None
    page = new_stealth_page(ctx)
    try:
        target_area = safe_float(lot.get('Площ'))
        page.goto('https://www.avito.ru/', timeout=20000, wait_until='domcontentloaded')
        time.sleep(2)
        page.goto(url, timeout=30000, wait_until='domcontentloaded')
        try:
            page.wait_for_selector('[data-marker="item"], [data-marker="catalog-serp"], [data-marker="no-items"], .no-search-results-main', timeout=15000)
        except Exception:
            pass
        page.evaluate('window.scrollTo(0, document.body.scrollHeight / 2)')
        time.sleep(1)
        page.evaluate('window.scrollTo(0, document.body.scrollHeight)')
        time.sleep(2)
        html = page.content()
        dom_results = _parse_dom(page)
        if dom_results:
            results.extend(dom_results)
            logger.info('Авито DOM: %d предложений', len(dom_results))
        if not results:
            results.extend(_json_fallback(html))
            results.extend(_regex_fallback(html))
        if target_area > 0:
            avito_pm2 = _market_price(ctx, page, url, target_area, lot)
        target_floors = safe_int(lot.get('Этажей'))
        filtered_results = []
        for o in results:
            o_floors = o.get('floors', 0)
            if floors_match(o_floors, target_floors):
                o['price_m2_adj'] = o.get('price_m2', 0)
                o['floor_coef'] = 1.0
                filtered_results.append(o)
                logger.debug('Авито %.1fм²  %.0f ₽/м²  цена %s ₽', o.get('area', 0), o.get('price_m2', 0), f'{o.get("price", 0):,}'.replace(',', ' '))
            else:
                logger.debug('Авито SKIP этажность: аналог %d эт, цель %d эт', o_floors, target_floors)
        results = filtered_results
        logger.info('Авито: аналогов=%d, оценка=%s ₽/м²', len(results), f'{avito_pm2:.0f}' if avito_pm2 else 'нет')
        if results:
            grouped = defaultdict(list)
            street_types = '(ул\\.|улица|пер\\.|переулок|просп\\.|проспект|бульвар|блвд|наб\\.|набережная|шоссе|тракт|проезд)'
            for o in results:
                addr_str = o.get('address') or lot.get('Адрес') or ''
                street_m = re.search(f'({street_types}\\s+[А-Яа-я0-9\\s\\-ё]+)', addr_str, re.IGNORECASE)
                if street_m:
                    street = street_m.group(1).strip()
                else:
                    parts = [p.strip() for p in addr_str.split(',') if p.strip()]
                    street = parts[-2] if len(parts) > 1 else addr_str.strip() or 'Неизвестная улица'
                floors = o.get('floors', 0) or 'не указана'
                grouped[street, floors].append(o)
            logger.info('📊 Промежуточные результаты Авито (отобранные аналоги по улицам):')
            for (street, floors), items in grouped.items():
                avg_m2 = sum((o.get('price_m2_adj', 0) for o in items)) / len(items)
                floors_s = f'{floors}' if isinstance(floors, int) else floors
                logger.info('   ├─ %s, %s эт., лотов: %d, ср. цена: %.0f ₽/м²', street, floors_s, len(items), avg_m2)
        else:
            logger.info('📊 Промежуточные результаты Авито: отобранные аналоги отсутствуют')
        return (results, avito_pm2)
    except Exception as e:
        import traceback
        logger.warning('Авито ошибка: %s', e)
        logger.debug(traceback.format_exc())
        return ([], None)
    finally:
        try:
            page.close()
        except Exception:
            pass

def _parse_dom(page) -> list:
    results = []
    try:
        items = page.locator('[data-marker="item"]').all()
        logger.info('Авито DOM найдено items: %d', len(items))
        for item in items:
            try:
                price = _extract_price_pw(item)
                if price <= 0:
                    continue
                title = ''
                title_el = item.locator('[data-marker="item-title"]')
                if title_el.count():
                    title = title_el.first.inner_text()
                area = _extract_area(title)
                if area <= 0:
                    continue
                floor, floors = _extract_floors(title)
                price_m2 = _extract_price_m2_pw(item)
                if not price_m2:
                    price_m2 = round(price / area) if area > 0 else 0
                address = ''
                addr_el = item.locator('[data-marker="item-address"]')
                if addr_el.count():
                    address = addr_el.first.inner_text()
                if not valid_offer(price, area):
                    continue
                results.append({'price': price, 'area': area, 'price_m2': price_m2, 'floor': floor, 'floors': floors, 'address': address})
            except Exception as e:
                logger.debug('Авито DOM pw ошибка карточки: %s', e)
    except Exception as e:
        logger.warning('Авито DOM pw общая ошибка: %s', e)
    if not results:
        results.extend(_parse_dom_bs4(page))
    logger.info('Авито DOM итого: %d', len(results))
    return results

def _parse_dom_bs4(page) -> list:
    results = []
    try:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(page.content(), 'html.parser')
        for item in soup.find_all(attrs={'data-marker': 'item'}):
            try:
                price = 0
                price_el = item.find(attrs={'data-marker': 'item-price-value'})
                if price_el:
                    raw = price_el.get('content') or price_el.get_text(' ', strip=True)
                    cleaned = re.sub(r'\D', '', str(raw))
                    price = int(cleaned) if cleaned else 0
                if price <= 0:
                    continue
                title_el = item.find(attrs={'data-marker': 'item-title'})
                title = title_el.get_text(' ', strip=True) if title_el else ''
                area = _extract_area(title)
                if area <= 0:
                    continue
                floor, floors = _extract_floors(title)
                price_m2 = round(price / area) if area > 0 else 0
                addr_el = item.find(attrs={'data-marker': 'item-address'})
                address = addr_el.get_text(' ', strip=True) if addr_el else ''
                if not valid_offer(price, area):
                    continue
                results.append({'price': price, 'area': area, 'price_m2': price_m2, 'floor': floor, 'floors': floors, 'address': address})
            except Exception:
                continue
        logger.info('Авито DOM bs4 распарсено: %d', len(results))
    except Exception as e:
        logger.warning('Авито DOM bs4 ошибка: %s', e)
    return results

def _json_fallback(html: str) -> list:
    results = []
    patterns = ('window\\.__initialData__\\s*=\\s*"(.+?)";\\s*\\n', 'window\\.__initialData__\\s*=\\s*(\\{.+?\\});\\s*\\n', '<script id="__NEXT_DATA__"[^>]*>(.*?)</script>')
    for pat in patterns:
        m = re.search(pat, html, re.DOTALL)
        if not m:
            continue
        raw = m.group(1)
        try:
            if raw.startswith('"') or (raw and raw[0] != '{' and (raw[0] != '[')):
                try:
                    raw = json.loads(f'"{raw}"') if not raw.startswith('{') else raw
                except Exception:
                    raw = raw.encode('utf-8').decode('unicode_escape')
            data = json.loads(raw) if isinstance(raw, str) else raw
            extract_offers_json(data, results)
        except Exception:
            continue
    if results:
        logger.info('Авито JSON fallback: %d предложений', len(results))
    return results

def _regex_fallback(html: str) -> list:
    results = []
    prices = []
    for m in re.finditer(r'([\d\s]{5,12})\s*(?:₽|руб\.)', html):
        p = int(re.sub(r'\D', '', m.group(1)) or 0)
        if 300000 <= p <= 150000000:
            prices.append(p)
    areas = []
    for m in re.finditer(r'([\d]+[.,]?\d*)\s*м²', html):
        try:
            a = float(m.group(1).replace(',', '.'))
            if 10 < a < 500:
                areas.append(a)
        except ValueError:
            pass
    for p, a in zip(prices[:20], areas[:20]):
        if valid_offer(p, a):
            results.append({'price': p, 'area': a, 'price_m2': round(p / a), 'floors': 0, 'floor': 0})
    if results:
        logger.info('Авито regex fallback: %d предложений', len(results))
    return results

def _market_price(ctx, page, url: str, target_area: float, lot: dict) -> Optional[float]:
    min_area = target_area * 0.75
    max_area = target_area * 1.25
    prices_m2: list = []
    try:
        content = page.content()
        if 'Доступ ограничен' in content or 'Пожалуйста, подтвердите, что вы не робот' in content:
            logger.warning('Авито: Заблокирован капчей')
            try:
                page.screenshot(path='avito_captcha.png')
            except Exception:
                pass
            return None
        badge_selectors = ('div[class*="styles-module-content"]:has-text("Рыночная цена")', 'span[class*="styles-module-content"]:has-text("Рыночная цена")', 'div:has-text("Рыночная цена")', 'span:has-text("Рыночная цена")')
        for sel in badge_selectors:
            try:
                badge_elements = page.locator(sel).all()
                for idx, card in enumerate(badge_elements[:30]):
                    try:
                        card_text = card.inner_text()
                        price_m = re.search(r'([\d\s ]+)(?:до|–|-)\s*([\d\s ]+)\s*₽', card_text)
                        area_match = re.search(r'(\d+(?:[.,]\d+)?)\s*м²', card_text)
                        if not price_m:
                            continue
                        p_low = int(re.sub(r'\s| ', '', price_m.group(1)) or 0)
                        p_high = int(re.sub(r'\s| ', '', price_m.group(2)) or 0)
                        if p_low <= 0 or p_high <= 0:
                            continue
                        mid_price = (p_low + p_high) / 2
                        c_area = float(area_match.group(1).replace(',', '.')) if area_match else target_area
                        if c_area <= 0:
                            continue
                        if min_area <= c_area <= max_area or not area_match:
                            prices_m2.append(mid_price / c_area)
                    except Exception as e:
                        logger.debug('Авито оценка: ошибка плашки: %s', e)
                if prices_m2:
                    break
            except Exception:
                continue
        logger.info('Авито оценка: плашек распарсено: %d', len(prices_m2))
        if not prices_m2:
            logger.info("Плашка 'Рыночная цена' не найдена. Попытка открыть карточку объявления...")
            try:
                item_link_el = page.locator('[data-marker="item"] a[data-marker="item-title"]').first
                if item_link_el.count():
                    lot_url = item_link_el.get_attribute('href') or ''
                    if lot_url and (not lot_url.startswith('http')):
                        lot_url = 'https://www.avito.ru' + lot_url
                    if lot_url.startswith('http'):
                        logger.info('Открываем карточку лота: %s', lot_url)
                        lot_page = new_stealth_page(ctx)
                        try:
                            lot_page.goto(lot_url, timeout=30000, wait_until='domcontentloaded')
                            time.sleep(2)
                            detailed_data = _parse_detailed_lot_page(lot_page)
                            if detailed_data.get('market_price') and target_area > 0:
                                prices_m2.append(detailed_data['market_price'] / target_area)
                            # FIX: Этажей/Дом тип/Дом год из чужого объявления (аналога)
                            # в БД целевого лота НЕ пишем — параметры дома берутся
                            # из его собственной карточки (patch_lot_dict) или НСПД/ОСМ.
                        except Exception as ex:
                            logger.warning('Ошибка при парсинге карточки лота: %s', ex)
                        finally:
                            try:
                                lot_page.close()
                            except Exception:
                                pass
                    else:
                        logger.info('Не удалось найти ссылку на объявление для перехода.')
            except Exception as e:
                logger.debug('Авито оценка: ошибка: %s', e)
        if not prices_m2:
            try:
                items = page.locator('div[data-marker="item"]').all()
                for item in items[:15]:
                    try:
                        price_loc = item.locator('[data-marker="item-price"]')
                        price_val = 0
                        if price_loc.count():
                            raw = price_loc.first.inner_text()
                            price_val = int(re.sub(r'\D', '', raw) or 0)
                        title_loc = item.locator('[data-marker="item-title"]')
                        item_area = 0.0
                        if title_loc.count():
                            item_area = _extract_area(title_loc.first.inner_text())
                        if price_val > 0 and min_area <= item_area <= max_area:
                            prices_m2.append(price_val / item_area)
                    except Exception:
                        continue
                logger.info('Авито оценка: обычных аналогов: %d', len(prices_m2))
            except Exception as e:
                logger.debug('Авито оценка: ошибка: %s', e)
        if not prices_m2:
            return None
        return median(prices_m2) if len(prices_m2) > 2 else mean(prices_m2)
    except Exception as e:
        logger.warning('Авито оценка: ошибка: %s', e)
        return None

def _parse_detailed_lot_page(lot_page) -> dict:
    data = {'market_price': None, 'floors': None, 'house_type': None, 'build_year': None}
    try:
        market_price_loc = lot_page.locator('span:has-text("Рыночная цена"), div:has-text("Рыночная цена")').first
        if market_price_loc.count():
            try:
                parent_text = market_price_loc.locator('xpath=..').inner_text()
            except Exception:
                parent_text = market_price_loc.inner_text()
            price_m = re.search(r'([\d\s ]+)(?:до|–|-)\s*([\d\s ]+)\s*₽', parent_text)
            if price_m:
                p_low = int(re.sub(r'\s| ', '', price_m.group(1)) or 0)
                p_high = int(re.sub(r'\s| ', '', price_m.group(2)) or 0)
                if p_low > 0 and p_high > 0:
                    data['market_price'] = (p_low + p_high) / 2
        block_text = ''
        for sel in ('xpath=//h2[contains(text(), "О доме")]/following-sibling::div', 'div:has(> h2:has-text("О доме"))', 'h2:has-text("О доме"), h2:has-text("Строительство")'):
            try:
                block_element = lot_page.locator(sel).first
                if block_element.count():
                    block_text = block_element.inner_text()
                    if block_text:
                        break
            except Exception:
                continue
        if block_text:
            year_m = re.search(r'(?:Год постройки|Построен)[^\d]*(\d{4})', block_text)
            if year_m:
                data['build_year'] = int(year_m.group(1))
            type_m = re.search(r'Тип дома\s*[:\n]?\s*([А-Яа-яёA-Za-z\-]+)', block_text)
            if type_m:
                data['house_type'] = type_m.group(1)
            floors_m = re.search(r'(?:Количество этажей|Этажность)\s*[:\n]?\s*(\d+)', block_text)
            if floors_m:
                data['floors'] = int(floors_m.group(1))
    except Exception as e:
        logger.debug('Ошибка сбора параметров внутри карточки лота: %s', e)
    return data

# Разрешённые для записи в БД поля — только рыночные расчёты. Параметры дома
# (Этажей/Дом тип/Дом год) не входят в список: их нельзя брать из аналогов.
_MARKET_DB_FIELDS = {'cost_index', 'market_m2', 'market_mid', 'market_low', 'market_high', 'discount_pct', 'analogs_count', 'market_sources', 'avito_algorithm_m2'}

def _update_db_lot(lot_id: str, data: dict) -> None:
    safe = {k: v for k, v in (data or {}).items() if k in _MARKET_DB_FIELDS}
    if not safe:
        logger.debug('_update_db_lot: нет разрешённых полей в %s (пропуск)', list((data or {}).keys()))
        return
    try:
        from database import update_lot_fields, DB_PATH
        update_lot_fields(lot_id, safe, DB_PATH)
        logger.info('Сохранено в БД для ID %s: %s', lot_id, list(safe))
    except Exception as e:
        logger.warning('Ошибка сохранения в БД для ID %s: %s', lot_id, e)

def _extract_area(text: str) -> float:
    if not text:
        return 0.0
    m = re.search(r'([\d]+[.,]?\d*)\s*м[²2]', text)
    if not m:
        return 0.0
    try:
        return float(m.group(1).replace(',', '.'))
    except ValueError:
        return 0.0

def _extract_floors(text: str) -> tuple:
    if not text:
        return (0, 0)
    m = re.search(r'(\d+)\s*/\s*(\d+)\s*эт', text)
    if not m:
        m = re.search(r'(\d+)\s*из\s*(\d+)', text)
    if m:
        return (int(m.group(1)), int(m.group(2)))
    return (0, 0)

def _extract_price_pw(item) -> int:
    for sel in ('[data-marker="item-price-value"]', '[itemprop="price"]', '[class*="price-noaccent"]', '[class*="price_value"]', '[class*="priceStep"] span'):
        try:
            el = item.locator(sel)
            if not el.count():
                continue
            raw = el.first.get_attribute('content') or el.first.inner_text()
            cleaned = re.sub(r'\D', '', str(raw or ''))
            if cleaned:
                return int(cleaned)
        except Exception:
            continue
    return 0

def _extract_price_m2_pw(item) -> int:
    for sel in ('[class*="inlineNormalized"]', '[class*="price-inline"]', '[class*="priceStep"] [class*="norm"]'):
        try:
            el = item.locator(sel)
            if not el.count():
                continue
            txt = el.first.inner_text()
            nums = re.findall(r'[\d\s]+', txt)
            for n in nums:
                cleaned = re.sub(r'\D', '', n)
                if cleaned and len(cleaned) >= 4:
                    return int(cleaned)
        except Exception:
            continue
    return 0
