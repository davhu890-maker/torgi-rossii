import logging
import time
import re
from typing import Optional
from collections import defaultdict
from .base import new_stealth_page, floor_coef, floors_match
from .url_builders import yandex_url, yandex_bbox_url
logger = logging.getLogger(__name__)
logger.info('script Яндекс: ')
_SERP_JS = '() => {\n    const stopEl = document.querySelector(\'[class*="OffersSerp__extendedOffersTitle"]\');\n    const data   = [];\n    const links  = [];\n\n    const cards = Array.from(document.querySelectorAll(\n        \'[class*="OffersSerpItem__info"]\'\n    )).map(el => el.closest(\'[class*="OffersSerpItem"]\') || el.parentElement)\n      .filter(Boolean);\n\n    cards.forEach(card => {\n        if (stopEl && !(card.compareDocumentPosition(stopEl) & Node.DOCUMENT_POSITION_FOLLOWING))\n            return;\n\n        const linkEl = card.querySelector(\'a[href*="/offer/"]\');\n        if (linkEl && links.length < 3) links.push(linkEl.href);\n\n        const titleEl = card.querySelector(\'[class*="OffersSerpItemTitle__title"]\');\n        if (!titleEl) return;\n        const title  = titleEl.innerText || "";\n        const areaM  = title.match(/([\\d]+[.,]?\\d*)\\s*м²/);\n        const floorM = title.match(/(\\d+)\\s*этаж\\s*из\\s*(\\d+)/);\n        const area   = areaM  ? parseFloat(areaM[1].replace(\',\', \'.\')) : 0;\n        const floor  = floorM ? parseInt(floorM[1]) : 0;\n        const floors = floorM ? parseInt(floorM[2]) : 0;\n\n        let price = 0;\n        const priceEl = card.querySelector(\n            \'[class*="OfferPriceLabel__priceWithTrend"] span, \' +\n            \'[class*="OfferPriceLabel__price"] span, \' +\n            \'[class*="PriceLabel__price"]\'\n        );\n        if (priceEl) {\n            price = parseInt(priceEl.innerText.replace(/\\D/g, \'\'), 10) || 0;\n        }\n        if (!price) {\n            const meta = card.querySelector(\'[itemprop="price"]\');\n            if (meta) price = parseInt(meta.getAttribute(\'content\') || \'\', 10) || 0;\n        }\n\n        let price_m2 = 0;\n        const ppmEl = card.querySelector(\'[class*="OffersSerpItem__price-detail"]\');\n        if (ppmEl) {\n            const m = ppmEl.innerText.match(/([\\d\\s]+)\\s*₽/);\n            if (m) price_m2 = parseInt(m[1].replace(/\\s/g, \'\'), 10) || 0;\n        }\n        if (!price_m2 && price > 0 && area > 0)\n            price_m2 = Math.round(price / area);\n\n        // Извлечение адреса лота на Яндексе\n        const addressEl = card.querySelector(\'[class*="address"], [class*="Address"], [class*="OffersSerpItem__address"]\');\n        const address = addressEl ? addressEl.innerText : "";\n\n        data.push({ area, floor, floors, price, price_m2, address });\n    });\n    return { data, links };\n}'
_OFFER_HOUSE_JS = '() => {\n    let floors = 0, house_type = "", year = 0;\n\n    function norm(s) {\n        return (s || "").replace(/\\u00a0/g, " ").trim();\n    }\n\n    const textEls = document.querySelectorAll(\'[class*="OfferCardFeature__text"]\');\n    textEls.forEach(el => {\n        const txt = norm(el.getAttribute("title") || el.innerText || "");\n        if (!txt) return;\n\n        if (!year && /Дом/i.test(txt)) {\n            const m = txt.match(/((?:19|20)\\d{2})/);\n            if (m) year = parseInt(m[1]);\n        }\n        if (!floors) {\n            const m = txt.match(/^(\\d+)\\s*эт/i);\n            if (m) floors = parseInt(m[1]);\n        }\n        if (!house_type) {\n            if (/кирпично.?монолит|монолит/i.test(txt)) house_type = "Монолитный";\n            else if (/панел/i.test(txt))                 house_type = "Панельный";\n            else if (/кирпич/i.test(txt))                house_type = "Кирпичный";\n            else if (/блоч/i.test(txt))                  house_type = "Блочный";\n            else if (/деревян/i.test(txt))               house_type = "Деревянный";\n        }\n    });\n\n    if (!floors) {\n        const floorEl = document.querySelector(\n            \'[class*="OfferCardSummaryInfo__floor"], [class*="CardInfo__floor"]\'\n        );\n        if (floorEl) {\n            const m = norm(floorEl.getAttribute("title") || floorEl.innerText)\n                        .match(/из\\s*(\\d+)/i);\n            if (m) floors = parseInt(m[1]);\n        }\n    }\n\n    return { floors_min: floors, floors_max: floors, house_type, year };\n}'

def parse_yandex(ctx, url: str, lot: dict) -> tuple:
    results = []
    house_info = {}
    page = new_stealth_page(ctx)
    try:
        target_area = safe_float(lot.get('Площ'))
        target_floors = safe_int(lot.get('Этажей'))
        target_floor = safe_int(lot.get('Этаж'))
        page.goto(url, timeout=30000, wait_until='domcontentloaded')
        try:
            page.wait_for_selector('[class*="OffersSerpItem"]', timeout=15000)
        except Exception:
            logger.warning('Яндекс: карточки не появились за 15с')
        page.evaluate('window.scrollTo(0, document.body.scrollHeight)')
        time.sleep(2)
        raw = page.evaluate(_SERP_JS)
        results = (raw or {}).get('data', [])
        offer_links = (raw or {}).get('links', [])
        logger.info('Яндекс выдача: %d карточек, ссылок для дома: %d', len(results), len(offer_links))
        if offer_links:
            house_info = _fetch_house_info(ctx, offer_links[0])
            logger.info('Яндекс house_info: этажей=%s, тип=%s, год=%s', house_info.get('floors_max'), house_info.get('house_type'), house_info.get('year'))
            house_info = _merge_house_info(lot, house_info)
        filtered = _apply_filters(results, target_area, target_floor, target_floors, house_info, label='Яндекс')
        logger.info('Яндекс: всего=%d, прошло фильтр=%d', len(results), len(filtered))
        AREA_THRESH = 0.25
        similar_count = sum((1 for o in filtered if target_area > 0 and abs(o.get('area', 0) - target_area) / target_area <= AREA_THRESH)) if target_area > 0 else len(filtered)
        if similar_count < 5:
            from .base import get_city_cfg, get_property_type
            if get_property_type(lot) == 'apartment':
                city_cfg = get_city_cfg(lot.get('Город') or '')
                bbox_url = yandex_bbox_url(lot, city_cfg)
                if bbox_url:
                    filtered = _bbox_fallback(ctx, bbox_url, lot, target_area, target_floor, target_floors, house_info, already=filtered, similar_count=similar_count)
        if filtered:
            grouped = defaultdict(list)
            for o in filtered:
                addr_str = o.get('address') or lot.get('Адрес') or ''
                street_m = re.search('((?:ул\\.|улица|пер\\.|переулок|просп\\.|проспект|бульвар|блвд|наб\\.|набережная|шоссе|тракт|проезд)\\s+[А-Яа-я0-9\\s\\-ё]+)', addr_str, re.IGNORECASE)
                street = street_m.group(1).strip() if street_m else addr_str.split(',')[-2].strip() if len(addr_str.split(',')) > 1 else addr_str.strip() or 'Неизвестная улица'
                floors = o.get('floors', 0) or 'не указана'
                grouped[street, floors].append(o)
            logger.info('📊 Промежуточные результаты Яндекс (отобранные аналоги по улицам):')
            for (street, floors), items in grouped.items():
                avg_m2 = sum((o.get('price_m2_adj', 0) for o in items)) / len(items)
                logger.info('   ├─ %s, %s эт., лотов: %d, ср. цена: %.0f ₽/м²', street, f'{floors}' if isinstance(floors, int) else floors, len(items), avg_m2)
        else:
            logger.info('📊 Промежуточные результаты Яндекс: отобранные аналоги отсутствуют')
        return (filtered, house_info)
    except Exception as e:
        logger.warning('Яндекс ошибка: %s', e)
        return ([], {})
    finally:
        page.close()

def _fetch_house_info(ctx, offer_url: str) -> dict:
    logger.info('Яндекс: открываю объявление для house_info: %s', offer_url)
    page = new_stealth_page(ctx)
    try:
        page.goto(offer_url, timeout=20000, wait_until='domcontentloaded')
        try:
            page.wait_for_selector('[class*="OfferCardFeature"], [class*="BuildingFeatures"], [class*="CardFeature"]', timeout=10000)
        except Exception:
            pass
        time.sleep(1)
        return page.evaluate(_OFFER_HOUSE_JS) or {}
    except Exception as e:
        logger.warning('Яндекс: ошибка открытия объявления %s: %s', offer_url, e)
        return {}
    finally:
        page.close()

def _merge_house_info(lot: dict, house_info: dict) -> dict:
    """Возвращает house_info для локального использования в фильтре/оценке.

    FIX: в БД НЕ пишет — раньше этажность/год/тип дома целевого лота
    подменялись данными аналога с чужого объявления.
    """
    if not house_info:
        return {}
    logger.debug('house_info лота %s (локально, без записи в БД): %s', lot.get('Лот') or lot.get('id'), house_info)
    return house_info

def _apply_filters(raw_offers: list, target_area: float, target_floor: int, target_floors: int, house_info: dict, label: str='Яндекс') -> list:
    out = []
    for o in raw_offers:
        o_area = o.get('area', 0) or target_area
        o_floors = o.get('floors', 0)
        o_floor = o.get('floor', 0)
        o_pm2 = o.get('price_m2', 0)
        o['address'] = o.get('address', '')
        if o_pm2 <= 0 and o.get('price', 0) > 0 and (o_area > 0):
            o_pm2 = round(o['price'] / o_area)
            o['price_m2'] = o_pm2
        if o_pm2 <= 0:
            logger.debug('[%s] SKIP нет цены: площ=%.1f', label, o_area)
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
        eff_floors = o_floors or house_info.get('floors_max', 0)
        if not floors_match(eff_floors, target_floors):
            logger.debug('[%s] SKIP этажность: %d эт vs цель %d | %.1fм² %.0f ₽/м²', label, eff_floors, target_floors, o_area, o_pm2)
            continue
        k_total = round(k_area * k_floor, 3)
        adj = round(o_pm2 * k_total)
        o['price_m2_adj'] = adj
        o['k_area'] = round(k_area, 3)
        o['k_floor'] = round(k_floor, 3)
        o['k_total'] = k_total
        o['house_info'] = house_info
        logger.debug('[%s] OK: %.1fм² | %.0f → %.0f ₽/м² (k=%.3f)', label, o_area, o_pm2, adj, k_total)
        out.append(o)
    return out

def _bbox_fallback(ctx, bbox_url: str, lot: dict, target_area: float, target_floor: int, target_floors: int, house_info: dict, already: list, similar_count: int) -> list:
    logger.info('Яндекс bbox: мало аналогов (%d похожих), расширяем: %s', similar_count, bbox_url)
    page2 = new_stealth_page(ctx)
    try:
        page2.goto(bbox_url, timeout=30000, wait_until='domcontentloaded')
        try:
            page2.wait_for_selector('[class*="OffersSerpItem"]', timeout=15000)
        except Exception:
            pass
        page2.evaluate('window.scrollTo(0, document.body.scrollHeight)')
        time.sleep(2)
        raw2 = page2.evaluate(_SERP_JS)
        offers2 = (raw2 or {}).get('data', [])
        extra_filtered = _apply_filters(offers2, target_area, target_floor, target_floors, house_info, 'Яндекс bbox')
        existing_keys = {(o.get('area'), o.get('price_m2')) for o in already}
        added = 0
        for o in extra_filtered:
            key = (o.get('area'), o.get('price_m2'))
            if key not in existing_keys:
                o['note'] = 'bbox'
                o['bbox_url'] = bbox_url
                already.append(o)
                existing_keys.add(key)
                added += 1
        logger.info('Яндекс bbox: найдено=%d, прошло=%d, добавлено=%d', len(offers2), len(extra_filtered), added)
    except Exception as e:
        logger.warning('Яндекс bbox ошибка: %s', e)
    finally:
        page2.close()
    return already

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

