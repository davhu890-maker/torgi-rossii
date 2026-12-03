from __future__ import annotations
import logging
import time
from statistics import mean, median
from typing import List, Optional
logger = logging.getLogger(__name__)

def _empty_result() -> dict:
    return {'market_mid': None, 'market_m2': None, 'market_low': None, 'market_high': None, 'discount_pct': None, 'analogs_count': 0, 'sources': [], 'verdict': 'нет данных', 'links': [], 'source_details': {}, 'property_type': None, 'ok': False, 'insufficient_data': False, 'error': None}

def _pm2_list(offers: list) -> list:
    return [o.get('price_m2_adj') or o.get('price_m2', 0) for o in offers if (o.get('price_m2_adj') or o.get('price_m2', 0)) > 0]

def _scrape_sources(ctx, lot: dict, urls: dict, prop_type: str) -> tuple:
    from parsers import filter_fakes, parse_avito, parse_cian, parse_mirkvartir, parse_move, parse_yandex, source_stat
    prices_m2: list = []
    avito_pm2 = None
    house_info: dict = {}
    stats_by_source: dict = {}
    sources: list = []
    details: dict = {}
    analogs = 0
    url_yandex = urls.get('yandex')
    url_avito = urls.get('avito')
    url_cian = urls.get('cian')
    url_mk = urls.get('mk')
    url_move = urls.get('move')
    if url_yandex:
        logger.info('━━━ Яндекс ━━━  %s', url_yandex)
        try:
            ya_offers, house_info = parse_yandex(ctx, url_yandex, lot)
            logger.info('Яндекс house_info: %s', house_info)
            pm2_ya = filter_fakes(_pm2_list(ya_offers), 'Яндекс')
            if pm2_ya:
                prices_m2.extend(pm2_ya)
                sources.append(f'Яндекс: {len(pm2_ya)} аналогов (медиана {median(pm2_ya):.0f} ₽/м²)')
                analogs += len(pm2_ya)
                stats_by_source['Яндекс'] = {'count': len(pm2_ya), 'price': median(pm2_ya)}
                ya_display_url = next((o.get('bbox_url') for o in ya_offers if o.get('bbox_url')), url_yandex)
                details['Яндекс'] = source_stat(ya_offers, ya_display_url, house_info=house_info or None)
                logger.info('Яндекс итог: %d аналогов | медиана %.0f ₽/м²', len(pm2_ya), median(pm2_ya))
            else:
                details['Яндекс'] = {'count': 0, 'url': url_yandex, 'error': 'нет данных'}
        except Exception as e:
            logger.warning('Яндекс: ошибка (пропуск источника): %s', e)
            details['Яндекс'] = {'count': 0, 'url': url_yandex, 'error': str(e)}
            house_info = house_info or {}
        time.sleep(0.3)
    if url_avito:
        logger.info('━━━ Авито ━━━  %s', url_avito)
        try:
            av_offers, avito_pm2 = parse_avito(ctx, url_avito, lot)
            pm2_av = filter_fakes(_pm2_list(av_offers), 'Авито')
            if pm2_av:
                prices_m2.extend(pm2_av)
                sources.append(f'Авито: {len(pm2_av)} аналогов (медиана {median(pm2_av):.0f} ₽/м²)')
                analogs += len(pm2_av)
                stats_by_source['Авито (аналоги)'] = {'count': len(pm2_av), 'price': median(pm2_av)}
                details['Авито'] = source_stat(av_offers, url_avito, avito_pm2=avito_pm2)
                logger.info('Авито итог: %d аналогов | медиана %.0f ₽/м²%s', len(pm2_av), median(pm2_av), f' | оценка Авито: {avito_pm2:.0f} ₽/м²' if avito_pm2 else '')
            else:
                details['Авито'] = {'count': 0, 'url': url_avito, 'error': 'нет данных', **({'avito_estimate_m2': round(avito_pm2)} if avito_pm2 else {})}
        except Exception as e:
            logger.warning('Авито: ошибка (пропуск источника): %s', e)
            details['Авито'] = {'count': 0, 'url': url_avito, 'error': str(e)}
            avito_pm2 = None
        time.sleep(0.3)
    if url_cian:
        logger.info('━━━ ЦИАН ━━━  %s', url_cian)
        try:
            cian_offers = parse_cian(ctx, url_cian, lot)
            pm2_cian = filter_fakes(_pm2_list(cian_offers), 'ЦИАН')
            if pm2_cian:
                prices_m2.extend(pm2_cian)
                sources.append(f'ЦИАН: {len(pm2_cian)} аналогов (медиана {median(pm2_cian):.0f} ₽/м²)')
                analogs += len(pm2_cian)
                stats_by_source['ЦИАН'] = {'count': len(pm2_cian), 'price': median(pm2_cian)}
                details['ЦИАН'] = source_stat(cian_offers, url_cian)
                logger.info('ЦИАН итог: %d аналогов | медиана %.0f ₽/м²', len(pm2_cian), median(pm2_cian))
            else:
                details['ЦИАН'] = {'count': 0, 'url': url_cian, 'error': 'нет данных'}
        except Exception as e:
            logger.warning('ЦИАН: ошибка (пропуск источника): %s', e)
            details['ЦИАН'] = {'count': 0, 'url': url_cian, 'error': str(e)}
        time.sleep(0.3)
    if url_mk:
        logger.info('━━━ МирКвартир ━━━  %s', url_mk)
        try:
            mk_offers = parse_mirkvartir(ctx, url_mk, lot)
            pm2_mk = filter_fakes(_pm2_list(mk_offers), 'МирКвартир')
            if pm2_mk:
                prices_m2.extend(pm2_mk)
                sources.append(f'МирКвартир: {len(pm2_mk)} аналогов (медиана {median(pm2_mk):.0f} ₽/м²)')
                analogs += len(pm2_mk)
                stats_by_source['МирКвартир'] = {'count': len(pm2_mk), 'price': median(pm2_mk)}
                details['МирКвартир'] = source_stat(mk_offers, url_mk)
                logger.info('МирКвартир итог: %d аналогов | медиана %.0f ₽/м²', len(pm2_mk), median(pm2_mk))
            else:
                details['МирКвартир'] = {'count': 0, 'url': url_mk, 'error': 'нет данных'}
        except Exception as e:
            logger.warning('МирКвартир: ошибка (пропуск источника): %s', e)
            details['МирКвартир'] = {'count': 0, 'url': url_mk, 'error': str(e)}
        time.sleep(0.3)
    if url_move:
        logger.info('━━━ Move.ru ━━━  %s', url_move)
        try:
            move_offers = parse_move(ctx, url_move, lot)
            pm2_move = filter_fakes(_pm2_list(move_offers), 'Move')
            if pm2_move:
                prices_m2.extend(pm2_move)
                sources.append(f'Move: {len(pm2_move)} аналогов (медиана {median(pm2_move):.0f} ₽/м²)')
                analogs += len(pm2_move)
                stats_by_source['Move'] = {'count': len(pm2_move), 'price': median(pm2_move)}
                details['Move'] = source_stat(move_offers, url_move)
                logger.info('Move итог: %d аналогов | медиана %.0f ₽/м²', len(pm2_move), median(pm2_move))
            else:
                details['Move'] = {'count': 0, 'url': url_move, 'error': 'нет данных'}
        except Exception as e:
            logger.warning('Move: ошибка (пропуск источника): %s', e)
            details['Move'] = {'count': 0, 'url': url_move, 'error': str(e)}
        time.sleep(0.3)
    return (prices_m2, avito_pm2, house_info, stats_by_source, sources, details, analogs)

def _build_urls(lot: dict, city_cfg: dict, prop_type: str) -> dict:
    from parsers.url_builders import cian_url, yandex_url, avito_url, mirkvartir_url, move_url
    
    urls = {
        'cian': cian_url(lot, city_cfg, prop_type=prop_type),
        'yandex': yandex_url(lot, city_cfg, prop_type=prop_type),
        'avito': avito_url(lot, city_cfg, prop_type=prop_type),
        'mk': None,
        'move': None
    }
    
    # МирКвартир и Move поддерживаем только для квартир
    if prop_type == 'apartment':
        urls['mk'] = mirkvartir_url(lot, city_cfg)
        urls['move'] = move_url(lot)
        
    return urls

def estimate_market_value(lot: dict, db_path: str=None, ctx=None) -> dict:
    from parsers import build_links, filter_fakes, get_city_cfg, get_property_type, kadastral_estimate, new_browser_context, verdict as make_verdict
    from utils import parse_area, parse_price
    if db_path:
        lot = dict(lot)
        lot['_db_path'] = db_path
    result = _empty_result()
    area = parse_area(lot.get('Площ'))
    lot_price = parse_price(lot.get('Цена'))
    city = (lot.get('Город') or 'Ростов-на-Дону').strip()
    city_cfg = get_city_cfg(city)
    prop_type = get_property_type(lot)
    result['property_type'] = prop_type
    result['links'] = build_links(lot)
    if area <= 0:
        result['verdict'] = 'нет площади для оценки'
        result['ok'] = False
        result['insufficient_data'] = True
        logger.warning('Нет площади для оценки лота %s', lot.get('id') or lot.get('Лот'))
        return result
    logger.info('')
    logger.info('━━━ Анализ объекта: %s  [тип: %s]', lot.get('Адрес'), prop_type)
    urls = _build_urls(lot, city_cfg, prop_type)
    prices_m2: list = []
    avito_pm2 = None
    house_info: dict = {}
    stats_by_source: dict = {}
    owns_browser = ctx is None
    browser = None
    pw_cm = None
    try:
        if owns_browser:
            from playwright.sync_api import sync_playwright
            pw_cm = sync_playwright()
            pw = pw_cm.__enter__()
            browser, ctx = new_browser_context(pw)
        prices_m2, avito_pm2, house_info, stats_by_source, sources, details, analogs = _scrape_sources(ctx, lot, urls, prop_type)
        result['sources'] = sources
        result['source_details'] = details
        result['analogs_count'] = analogs
        result['ok'] = True
    except Exception as e:
        logger.error('Playwright ошибка: %s', e)
        result['error'] = str(e)
        result['ok'] = False
    finally:
        if owns_browser:
            try:
                if ctx is not None:
                    ctx.close()
            except Exception:
                pass
            try:
                if browser is not None:
                    browser.close()
            except Exception:
                pass
            if pw_cm is not None:
                try:
                    pw_cm.__exit__(None, None, None)
                except Exception:
                    pass
    if avito_pm2:
        from parsers.base import valid_offer
        if valid_offer(round(avito_pm2 * (area or 50)), area or 50):
            prices_m2.append(avito_pm2)
            stats_by_source['Авито (алгоритм)'] = {'count': 1, 'price': avito_pm2}
            result['avito_algorithm_m2'] = round(avito_pm2)
            logger.info('Оценка Авито добавлена в пул: %.0f ₽/м²', avito_pm2)
    if not prices_m2:
        from parsers import source_stat as _src_stat
        kad_m2 = kadastral_estimate(lot)
        if kad_m2:
            prices_m2.append(kad_m2)
            stats_by_source['Кадастровый метод'] = {'count': 1, 'price': kad_m2}
            result['sources'].append('Кадастровый × коэф.')
            result['source_details']['Кадастровый'] = _src_stat([{'price_m2': round(kad_m2), 'price_m2_adj': round(kad_m2), 'area': area, 'floor': 0, 'floors': 0, 'note': 'расчёт по кад. стоим.'}], '—')
    if prices_m2:
        final_prices = filter_fakes(prices_m2, 'итог')
        use_m2 = median(final_prices) if len(final_prices) > 2 else mean(final_prices)
        total = use_m2 * area
        result['market_m2'] = round(use_m2)
        result['market_mid'] = round(total)
        result['market_low'] = round(total * 0.85)
        result['market_high'] = round(total * 1.15)
        if lot_price > 0 and total > 0:
            disc = (1 - lot_price / total) * 100
            result['discount_pct'] = round(disc, 1)
            result['verdict'] = make_verdict(disc, lot_price, total)
        if stats_by_source:
            logger.info('📊 Распределение по источникам:')
            for src_name, info in stats_by_source.items():
                price_formatted = f'{info['price']:,.0f}'.replace(',', ' ')
                logger.info('   ├─ %-20s: лотов: %2d | медиана: %s ₽/м²', src_name, info['count'], price_formatted)
        logger.info('═══ ИТОГ [%s] ═══ аналогов=%d | медиана=%.0f ₽/м² | площ=%.1fм² | оценка=%s ₽ | диапазон %s – %s ₽%s', prop_type, len(final_prices), use_m2, area, f'{total:,.0f}'.replace(',', ' '), f'{result['market_low']:,.0f}'.replace(',', ' '), f'{result['market_high']:,.0f}'.replace(',', ' '), f' | скидка {result['discount_pct']}%' if result['discount_pct'] else '')
        if house_info:
            result['house_info'] = house_info
    else:
        # FIX: без данных нельзя отдавать ok=True — иначе лот уходит с пустой оценкой
        result['verdict'] = 'нет аналогов для оценки'
        result['ok'] = False
        result['insufficient_data'] = True
        logger.warning('Нет аналогов для оценки лота %s — оценка недоступна', lot.get('id') or lot.get('Лот'))
    return result

def estimate_lots_batch(lots: List[dict], db_path: str=None) -> List[dict]:
    if not lots:
        return []
    from parsers import new_browser_context
    from playwright.sync_api import sync_playwright
    results: List[dict] = []
    with sync_playwright() as pw:
        browser, ctx = new_browser_context(pw)
        try:
            for i, lot in enumerate(lots, 1):
                lid = lot.get('Лот') or lot.get('id') or '?'
                logger.info('[MARKET %d/%d] лот %s', i, len(lots), lid)
                try:
                    results.append(estimate_market_value(lot, db_path=db_path, ctx=ctx))
                except Exception as e:
                    logger.error('[MARKET] лот %s: %s', lid, e)
                    r = _empty_result()
                    r['error'] = str(e)
                    r['ok'] = False
                    results.append(r)
                time.sleep(0.3)
        finally:
            try:
                ctx.close()
            except Exception:
                pass
            try:
                browser.close()
            except Exception:
                pass
    return results

