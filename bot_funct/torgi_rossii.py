import configparser
import json
import logging
import re
import socket
import struct
import time
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout
from utils import norm_price_str, parse_address_fields

logger = logging.getLogger(__name__)

try:
    from paths import BROWSER_PROFILE_DIR, CONFIG_PATH as _DEFAULT_CFG
    PROFILE_DIR = str(BROWSER_PROFILE_DIR)
    _DEFAULT_CONFIG = str(_DEFAULT_CFG)
except ImportError:
    PROFILE_DIR = str(Path(__file__).parent.parent / 'browser_profile')
    _DEFAULT_CONFIG = 'cfg/config_torgi.txt'

_SHARE_PATTERNS = [
    re.compile(p, re.I)
    for p in (
        'вид\\s+собственности[:\\s]+(?:общая\\s+)?долевая',
        'размер\\s+доли\\s*:',
        'доля\\s+в\\s+праве',
        '\\d+/\\d+\\s*дол[ия]',
        'долевая\\s+собственность',
        'доля\\s+в\\s+размере\\s+\\d+/\\d+',
    )
]


def _load_parser_config(cfg_path: str | None = None) -> dict:
    if not cfg_path:
        cfg_path = _DEFAULT_CONFIG
    c = configparser.ConfigParser()
    c.read(cfg_path, encoding='utf-8')
    s = 'PARSER'
    return {
        'base_url': c.get(s, 'base_url', fallback='https://xn----etbpba5admdlad.xn--p1ai'),
        'max_pages': c.getint(s, 'max_pages', fallback=20),
        'playwright_timeout': c.getint(s, 'playwright_timeout', fallback=30000),
        'page_delay': c.getfloat(s, 'page_delay', fallback=2.0),
        # Полный скан: не отбрасывать уже известные лоты, чтобы upsert обновлял
        # Цена/Дата/Sm2 у существующих записей.
        'refresh_existing': c.getboolean(s, 'refresh_existing', fallback=True),
    }


def _clean(t: Optional[str]) -> str:
    return re.sub('\\s+', ' ', t).strip() or '—' if t else '—'


def _norm_price(r: str) -> str:
    return norm_price_str(r)


_HOUSE_PATTERNS = [
    re.compile('\\bд(?:ом)?\\.?\\s*(\\d+(?:[./\\\\-]\\d+)*)\\b', re.IGNORECASE),
    re.compile('\\bу(?:ч(?:асток)?)?\\.?\\s*(?:№\\s*)?(\\d+(?:[./\\\\-]\\d+)*)\\b', re.IGNORECASE),
    re.compile('\\b(?:стр(?:оение)?|корп(?:ус)?)\\.?\\s*(\\d+(?:[./\\\\-]\\d+)*)\\b', re.IGNORECASE),
    re.compile('№\\s*(\\d+(?:[./\\\\-]\\d+)*)'),
    re.compile(',\\s*(\\d{1,4})\\s*$'),
]


def _find_house_num(text: str) -> str | None:
    if not text:
        return None
    best = None
    best_len = 0
    for pat in _HOUSE_PATTERNS:
        for m in pat.finditer(text):
            num = m.group(1).strip().rstrip('.,')
            if not num:
                continue
            if pat.pattern.startswith('\\bд(?:ом)?\\.?'):
                return num
            if len(num) > best_len:
                best_len = len(num)
                best = num
    return best


def _house_num_from_soup(soup) -> str | None:
    for row in soup.select('tr'):
        cells = row.find_all(['td', 'th'])
        if len(cells) >= 2 and 'адрес' in cells[0].get_text(strip=True).lower():
            n = _find_house_num(cells[1].get_text(strip=True))
            if n:
                return n
    for dt in soup.find_all('dt'):
        if 'адрес' in dt.get_text(strip=True).lower():
            dd = dt.find_next_sibling('dd')
            if dd:
                n = _find_house_num(dd.get_text(strip=True))
                if n:
                    return n
    for block in soup.find_all(['div', 'section', 'p']):
        txt = block.get_text(strip=True)
        if len(txt) > 20 and ('описани' in txt.lower()[:50] or 'адрес' in txt.lower()[:50]):
            n = _find_house_num(txt)
            if n and len(n) > 1:
                return n
    for tag_name in ('h1', 'title'):
        tag = soup.find(tag_name)
        if tag:
            n = _find_house_num(tag.get_text(strip=True))
            if n:
                return n
    return None


_TIP_IM_MAP = (
    ('Гараж', ('гараж', 'машино-место', 'машиноместо', 'бокс')),
    ('Жилой дом', ('жилой дом', 'жилого дома', 'коттедж', 'таунхаус', 'дача', 'домовладение')),
    ('Квартира', ('квартира', 'комната', 'апартамент')),
    (
        'Нежилое помещение',
        (
            'нежилое',
            'офис',
            'магазин',
            'торговое',
            'склад',
            'производств',
            'помещение свободного',
            'свободного назначения',
            'псн',
            'коммерческ',
            'здание',
            'строение',
            'сооружение',
            'кладовая',
            'кладовка',
            'подсобное помещение',
        ),
    ),
    ('Земельный участок', ('земельный участок', 'з/у', 'земельные участки')),
)


def _detect_tip_im(text: str) -> str:
    t = text.lower()
    for label, keywords in _TIP_IM_MAP:
        for kw in keywords:
            if kw in t:
                logger.info("  🏷️ Тип имущества определён как '%s' по ключевому слову '%s'", label, kw)
                return label
    return 'Квартира'


_HAS_HOUSE_RE = re.compile('\\bд(?:ом)?\\.?\\s*\\d+|\\bу(?:ч(?:асток)?)?\\.?\\s*(?:№\\s*)?\\d+', re.IGNORECASE)


def patch_lot_dict(lot: dict, soup) -> dict:
    address = (lot.get('Адрес') or '').strip()
    if address and (not _HAS_HOUSE_RE.search(address)):
        num = _house_num_from_soup(soup)
        if num:
            lot['Адрес'] = address.rstrip(', ') + f', д. {num}'
    parts = []
    if lot.get('Описание'):
        parts.append(str(lot['Описание']))
    h1_tag = soup.find('h1')
    if h1_tag:
        parts.append(h1_tag.get_text(strip=True))
    combined = ' '.join(parts).lower()
    if 'паркинг' in combined or 'машиноместо' in combined or 'машино-место' in combined:
        lot['ТипИм'] = 'Машиноместо'
    elif not lot.get('ТипИм') or lot['ТипИм'] == '—':
        if combined.strip():
            lot['ТипИм'] = _detect_tip_im(combined)
    return lot


def _extract_section(item) -> str:
    for li in item.select('.card-meta__list .card-meta__item'):
        if li.select_one('svg.card-meta__icon'):
            continue
        t = li.select_one('.card-meta__text')
        if t:
            tt = t.get_text(strip=True)
            if 'Аренда/безвозмездное' in tt:
                return 'Аренда'
            if 'Коммерческие торги' in tt:
                return 'Комм'
            if tt:
                return tt
    return 'Не указан'


def _extract_trade_type(item) -> str:
    b = item.select_one('.card__bids')
    if not b:
        return 'Не указан'
    tip = b.get('data-ico-tooltip', '').strip().lower()
    if not tip:
        return 'Не указан'
    if 'арестованному' in tip:
        return 'Арест'
    if 'аренда' in tip:
        return 'Аренда'
    if 'коммерческие' in tip:
        return 'Коммерческие'
    if 'публичные' in tip:
        return 'Публичные'
    if 'банкрот' in tip:
        return 'Банкротство'
    if 'залог' in tip:
        return 'Залог'
    if 'конфиск' in tip:
        return 'Конфискат'
    if 'приватизац' in tip:
        return 'Приватизация'
    return tip


def _extract_price(item) -> str:
    b = item.select_one('.card__bids')
    return _norm_price(b.get('data-current-bid', '0') if b else '0')


def _extract_photo(item, base: str) -> str:
    w = item.select_one('div.swiper-wrapper.card-gallery__wrapper, div[class*="gallery"], .card-img')
    if w and (img := w.select_one('img')):
        src = (img.get('src') or img.get('data-src') or '').strip()
        if src.startswith('/'):
            src = base + src
        if src.startswith('http') and 'avatar' not in src.lower():
            return src
    return '—'


_LIST_LOT_SELECTOR = 'a[href*="/lot/"], article.card'
_GOTO_RETRIES = 3
_GOTO_RETRY_DELAY = 5.0


def _log_dns_status(url: str) -> None:
    try:
        host = urlparse(url).hostname
        if not host:
            return
        ascii_host = host.encode('idna').decode('ascii')
        infos = socket.getaddrinfo(ascii_host, 443)
        ips = sorted({info[4][0] for info in infos})
        logger.warning('  🌐 Системный DNS видит %s -> %s (проблема внутри Chromium/профиля)', ascii_host, ', '.join(ips[:3]))
    except OSError as e:
        logger.warning('  🌐 Системный DNS НЕ разрешает %s: %s (проверьте интернет/DNS/VPN)', url.split('?')[0], e)


def _find_lot_card(a, lid: str):
    card = a.find_parent(lambda tag: tag.name == 'div' and {'group', 'relative'}.issubset(tag.get('class') or ()))
    if card is not None:
        return card
    card = a.find_parent('article', class_='card')
    if card is not None:
        return card
    for parent in a.parents:
        if parent.name in ('body', 'html', '[document]'):
            break
        ids_inside = {
            m.group(1)
            for link in parent.select('a[href*="/lot/"]')
            if (m := re.search('/lot/(\\d+)', link.get('href', '')))
        }
        if len(ids_inside) > 1:
            break
        if parent.name in ('article', 'li') or (
            parent.name == 'div' and parent.find(string=re.compile('Текущая цена|Начальная цена', re.I))
        ):
            return parent
    return a.parent


def _parse_list_page(html: str, base: str):
    soup = BeautifulSoup(html, 'lxml')
    stubs, page_ids = ([], set())
    cards_by_id = {}
    for a in soup.select('a[href*="/lot/"]'):
        href = a.get('href', '')
        m_id = re.search('/lot/(\\d+)', href)
        if not m_id:
            continue
        lid = m_id.group(1)
        if lid in cards_by_id:
            continue
        card = _find_lot_card(a, lid)
        if card is not None:
            cards_by_id[lid] = (card, href)
    for lid, (it, raw_href) in cards_by_id.items():
        try:
            url = raw_href if raw_href.startswith('http') else base + raw_href
            page_ids.add(lid)
            price_val = '0'
            price_label = it.find(string=re.compile('Текущая цена|Начальная цена', re.I))
            if price_label and price_label.parent:
                price_span = price_label.parent.find_next_sibling('div')
                if price_span is None:
                    price_container = price_label.find_parent('div')
                    if price_container:
                        price_span = price_container.find_next_sibling('div')
                if price_span:
                    price_val = _norm_price(price_span.get_text(strip=True))
            if price_val == '0':
                price_val = _extract_price(it)
            photo_val = '—'
            img = it.select_one('img[alt^="lot-picture"]')
            if img:
                src = img.get('src') or img.get('data-src') or ''
                if src and 'not-image' not in src:
                    photo_val = src if src.startswith('http') else base + src
            if photo_val == '—':
                photo_val = _extract_photo(it, base)
            sec, tt = ('Не указан', 'Не указан')
            tags_container = it.select_one('.test.flex.items-center')
            if tags_container:
                tags = tags_container.find_all('span', class_='whitespace-nowrap')
                if len(tags) >= 2:
                    # tags[0] — площадка (ЦДТ, МЭТС и т.д.), tags[1] — секция
                    sec = tags[1].get_text(strip=True)
                trade_span = tags_container.select_one('span.truncate')
                if trade_span:
                    tt_raw = trade_span.get_text(strip=True).lower()
                    if 'публичн' in tt_raw:
                        tt = 'Публичка'
                    elif 'аукцион' in tt_raw:
                        tt = 'Аукцион'
                    else:
                        tt = trade_span.get_text(strip=True)
            if sec == 'Не указан':
                sec = _extract_section(it)
            if tt == 'Не указан':
                tt = _extract_trade_type(it)
            if 'арестован' in sec.lower():
                sec, tt = ('Арест', '')
            elif 'банкрот' in sec.lower():
                sec = 'Б'
            elif 'коммерческ' in sec.lower():
                sec = 'Комм'
            stubs.append({
                'Лот': lid,
                'Секция': sec,
                'Тип торгов': tt,
                'Площадка': '—',
                'Цена': price_val,
                'Фото': photo_val,
                'Ссылка': url,
                'Дата': '—',
                'Адрес': '—',
                'Город': '—',
                'Площ': '—',
                'Этаж': '—',
                'Кадастровый': '—',
                'Актуальность': '1',
                'Описание': '—',
                'Примечание': '—',
                'Ценакад': '—',
                'Sm2': '—',
                'м2кад': '—',
                'Собсв': '—',
                'Огранич': '—',
                'ТипИм': '—',
                'Тип улицы': '—',
                'Улица': '—',
                'Дом': '—',
                'Квартира': '—',
                'Индекс': '0',
            })
        except Exception as e:
            logger.warning('Ошибка карточки списка %s: %s', lid, e)
    return (stubs, page_ids)


_KEY_MAP = {
    'адрес': 'Адрес',
    'местонахождение': 'Адрес',
    'адрес объекта': 'Адрес',
    'площадь': 'Площ',
    'общая площадь': 'Площ',
    'площадь, кв.м': 'Площ',
    'этаж': 'Этаж',
    'этаж/этажей': 'Этаж',
    'количество этажей': 'Этажей',
    'кадастровый номер': 'Кадастровый',
    'кадастровый (условный) номер': 'Кадастровый',
    'начальная цена': 'Цена',
    'текущая цена': 'Цена',
    'дата окончания': 'Дата',
    'дата торгов': 'Дата',
    'тип имущества': 'ТипИм',
    'обременения': 'Огранич',
    'ограничения': 'Огранич',
}


def _extract_etp_link(soup, nd, base: str) -> str:
    def is_ext(url: str) -> bool:
        if not url or not url.startswith('http'):
            return False
        return not any((s in url for s in ('xn----etbpba5admdlad', 'торgi-России', 'torgi-rossii')))

    def find_json(obj, *keys):
        if isinstance(obj, dict):
            for k in keys:
                if k in obj and obj[k] not in (None, '', [], {}):
                    return obj[k]
            for v in obj.values():
                if (r := find_json(v, *keys)) is not None:
                    return r
        elif isinstance(obj, list):
            for i in obj:
                if (r := find_json(i, *keys)) is not None:
                    return r
        return None

    if nd:
        for k in ('lotLink', 'tradingPlatformLink', 'platformLink', 'etpLink', 'tradeUrl', 'platformSite'):
            if (v := find_json(nd, k)) and isinstance(v, str) and is_ext(v):
                return v.strip()
    for pat in (re.compile('торги\\s+на\\s+ЭТП', re.I), re.compile('на\\s+ЭТП', re.I)):
        if (h := soup.find(string=pat)):
            if (c := h.find_parent(['div', 'section', 'article'])):
                for a in c.find_all('a', href=True):
                    hrf = a['href'].strip()
                    if hrf.startswith('/'):
                        hrf = base + hrf
                    if is_ext(hrf):
                        return hrf
    return '—'


def _has_share(txt: str) -> bool:
    return any((p.search(txt) for p in _SHARE_PATTERNS))


def parse_lot_detail(html: str, base: str) -> dict:
    soup = BeautifulSoup(html, 'lxml')
    txt = soup.get_text(' ', strip=True)
    data = {}
    meta_desc = soup.find('meta', attrs={'name': 'description'})
    if meta_desc and meta_desc.get('content'):
        raw_desc = BeautifulSoup(meta_desc['content'], 'lxml').get_text(' ', strip=True)
        data['Описание'] = _clean(raw_desc)[:1500]
    else:
        desc_block = soup.find(string=re.compile('Описание лота', re.I))
        if desc_block:
            acc_item = desc_block.find_parent('div', attrs={'data-slot': 'accordion-item'})
            if acc_item:
                content = acc_item.find('div', attrs={'data-slot': 'accordion-content'})
                if content:
                    data['Описание'] = _clean(content.get_text(' ', strip=True))[:1500]
    desc_str = data.get('Описание', '')
    m_cad = re.search('\\b(\\d{1,2}:\\d{1,2}:\\d{2,15}:\\d+)\\b', desc_str)
    if m_cad:
        data['Кадастровый'] = m_cad.group(1)
    m_area = re.search('(?:площадь[юя]?|S)\\s*[:=\\-]?\\s*([\\d.,]+)\\s*(?:кв\\.?\\s*м|м[²2])', desc_str, re.I)
    if not m_area:
        m_area = re.search('([\\d]+[.,]?\\d*)\\s*(?:кв\\.?\\s*м|м[²2])', desc_str, re.I)
    if m_area:
        data['Площ'] = m_area.group(1).replace(',', '.')
    end_lbl = soup.find(string=re.compile('Конец приема заявок|Окончание приема заявок', re.I))
    if end_lbl and end_lbl.parent:
        prev_p = end_lbl.parent.find_previous_sibling('p')
        if prev_p:
            data['Дата'] = _clean(prev_p.get_text(strip=True))
    m_addr = re.search('(?:по адресу|адрес\\s*(?:\\([^\\)]+\\)|ориентира)?)\\s*[:\\-]?\\s*(.+)', desc_str, re.I)
    if m_addr:
        raw_addr = m_addr.group(1)
        raw_addr = re.sub(',?\\s*вид собственности.*$', '', raw_addr, flags=re.I)
        raw_addr = re.sub(',?\\s*кадастровый.*$', '', raw_addr, flags=re.I)
        raw_addr = _clean(raw_addr.rstrip('.'))
        data.update(parse_address_fields(raw_addr))
        data['Адрес'] = raw_addr
    else:
        loc_label = soup.find(string=re.compile('Местонахождение', re.I))
        if loc_label:
            loc_parent = loc_label.find_parent('div')
            if loc_parent:
                loc_val = loc_parent.find_next_sibling('div')
                if loc_val:
                    data['Адрес'] = _clean(loc_val.get_text(' ', strip=True))
    price_label = soup.find(string=re.compile('Текущая цена', re.I))
    if price_label:
        price_container = price_label.find_parent('div')
        if price_container:
            price_val_container = price_container.find_next_sibling('div')
            if price_val_container:
                first_span = price_val_container.find('span')
                raw_p = first_span.get_text(strip=True) if first_span else price_val_container.get_text(' ', strip=True)
                data['Цена'] = _norm_price(raw_p)
    etp_label = soup.find(string=re.compile('Лот на ЭТП|Торги на ЭТП', re.I))
    if etp_label:
        etp_link = etp_label.find_parent('a')
        if etp_link and etp_link.get('href'):
            data['Площадка'] = etp_link.get('href')
    main_img = soup.select_one('div[role="group"] img')
    if main_img:
        src = main_img.get('src') or main_img.get('data-src') or ''
        if src and 'not-image' not in src:
            data['Фото'] = src if src.startswith('http') else base + src
    text_to_check_for_shares = f'{txt} {desc_str}'
    if _has_share(text_to_check_for_shares):
        cur = data.get('Огранич', '—') or '—'
        if cur in ('—', '', None):
            data['Огранич'] = 'доля'
        elif 'доля' not in cur.lower():
            data['Огранич'] = f'{cur}; доля'
        logger.info(f"  ⚠️ Обнаружена долевая собственность → Огранич='{data['Огранич']}'")
    data = patch_lot_dict(data, soup)
    return data


_STEALTH_INIT = "Object.defineProperty(navigator,'webdriver',{get:()=>undefined});window.chrome={runtime:{}};"


def _clean_stale_profile_locks(profile_dir: str) -> None:
    p = Path(profile_dir)
    if not p.is_dir():
        return
    for name in ('SingletonLock', 'SingletonCookie', 'SingletonSocket', 'lockfile', 'DevToolsActivePort'):
        lock = p / name
        if lock.exists():
            try:
                lock.unlink()
                logger.warning('Удалён stale browser lock: %s', lock)
            except OSError as e:
                logger.warning('Не удалось удалить %s: %s', lock, e)


def _skip_dns_name(buf: bytes, pos: int) -> int:
    while pos < len(buf):
        ln = buf[pos]
        if ln == 0:
            return pos + 1
        if ln & 192 == 192:
            return pos + 2
        pos += 1 + ln
    return len(buf)


def _udp_dns_a_lookup(
    ascii_host: str,
    dns_servers: tuple[str, ...] = ('77.88.8.8', '8.8.8.8', '1.1.1.1'),
    timeout: float = 3.0,
) -> Optional[str]:
    txid = 4660
    header = struct.pack('!HHHHHH', txid, 256, 1, 0, 0, 0)
    qname = b''.join((bytes([len(p)]) + p.encode('ascii') for p in ascii_host.strip('.').split('.'))) + b'\x00'
    query = header + qname + struct.pack('!HH', 1, 1)
    for server in dns_servers:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.settimeout(timeout)
                s.sendto(query, (server, 53))
                resp, _ = s.recvfrom(512)
            if len(resp) < 12 or struct.unpack('!H', resp[:2])[0] != txid:
                continue
            qdcount, ancount = struct.unpack('!HH', resp[4:8])
            if ancount == 0:
                continue
            pos = 12
            for _ in range(qdcount):
                pos = _skip_dns_name(resp, pos) + 4
            for _ in range(ancount):
                if pos >= len(resp):
                    break
                pos = _skip_dns_name(resp, pos)
                if pos + 10 > len(resp):
                    break
                rtype, rclass, _ttl, rdlen = struct.unpack('!HHIH', resp[pos : pos + 10])
                pos += 10
                if rtype == 1 and rclass == 1 and (rdlen == 4) and (pos + 4 <= len(resp)):
                    return socket.inet_ntoa(resp[pos : pos + 4])
                pos += rdlen
        except OSError:
            continue
    return None


def _build_host_resolver_rules(urls: list[str]) -> Optional[str]:
    rules = []
    seen_hosts = set()
    for url in urls:
        host = urlparse(url).hostname
        if not host:
            continue
        ascii_host = host.encode('idna').decode('ascii')
        if ascii_host in seen_hosts:
            continue
        seen_hosts.add(ascii_host)
        ip = None
        try:
            infos = socket.getaddrinfo(ascii_host, 443, socket.AF_INET)
            if infos:
                ip = infos[0][4][0]
        except OSError:
            pass
        if not ip:
            ip = _udp_dns_a_lookup(ascii_host)
            if ip:
                logger.info('🌐 Резервный UDP DNS разрешил %s -> %s', ascii_host, ip)
        if ip:
            rules.append(f'MAP {ascii_host} {ip}')
    return ', '.join(rules) if rules else None


def _launch_torgi_context(
    pw,
    headless: bool = True,
    use_profile: bool = True,
    host_resolver_rules: Optional[str] = None,
):
    launch_args = [
        '--disable-blink-features=AutomationControlled',
        '--no-sandbox',
        '--disable-features=DnsOverHttps,AsyncDns',
    ]
    if host_resolver_rules:
        launch_args.append(f'--host-resolver-rules={host_resolver_rules}')
    if use_profile:
        _clean_stale_profile_locks(PROFILE_DIR)
        try:
            ctx = pw.chromium.launch_persistent_context(
                user_data_dir=PROFILE_DIR,
                headless=headless,
                viewport={'width': 1366, 'height': 768},
                user_agent='Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36',
                args=launch_args,
                ignore_default_args=['--enable-automation'],
                timeout=60000,
            )
            ctx.set_default_timeout(30000)
            ctx.set_default_navigation_timeout(45000)
            return ctx
        except Exception as e:
            logger.warning('persistent profile не открылся (%s) — fallback без профиля', e)
    browser = pw.chromium.launch(headless=headless, args=launch_args)
    ctx = browser.new_context(
        viewport={'width': 1366, 'height': 768},
        user_agent='Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36',
    )
    ctx._torgi_browser = browser
    ctx.set_default_timeout(30000)
    ctx.set_default_navigation_timeout(45000)
    return ctx


def _close_torgi_context(ctx) -> None:
    browser = getattr(ctx, '_torgi_browser', None)
    try:
        ctx.close()
    except Exception:
        pass
    if browser is not None:
        try:
            browser.close()
        except Exception:
            pass


def _find_next_page_url(page, base: str, next_pnum: int) -> Optional[str]:
    nxt_loc = page.locator('a[rel="next"]')
    try:
        if nxt_loc.count() > 0:
            nxt = nxt_loc.first
            if nxt.is_visible(timeout=2000):
                if (h := nxt.get_attribute('href')):
                    return h if h.startswith('http') else base + h
    except Exception:
        pass
    page_re = re.compile(f'(?:[?&])page={next_pnum}(?:&|$)')
    try:
        for link in page.locator(f'a[href*="page={next_pnum}"]').all():
            h = link.get_attribute('href') or ''
            if page_re.search(h) and link.is_visible(timeout=500):
                return h if h.startswith('http') else base + h
    except Exception:
        pass
    return None


def _collect_lot_stubs_on_page(
    page,
    base_urls: list,
    existing_lot_ids: set,
    base: str,
    max_pages: int,
    timeout: int,
    delay: float,
    refresh_existing: bool = True,
):
    collected, seen = ([], set())
    # proc — только защита от дублей на страницах, а не список известных лотов
    proc = set()
    existing_ids = {str(x) for x in (existing_lot_ids or ())}
    for url0 in base_urls:
        logger.info('➡️ Листинг: %s', url0)
        cur, pnum = (url0, 0)
        while cur and pnum < max_pages:
            pnum += 1
            logger.info('  📄 Стр. %d', pnum)
            loaded = False
            for attempt in range(1, _GOTO_RETRIES + 1):
                try:
                    page.goto(cur, timeout=timeout, wait_until='domcontentloaded')
                    loaded = True
                    break
                except Exception as e:
                    err_str = str(e)
                    logger.warning(
                        '  ⚠️ Ошибка загрузки (попытка %d/%d): %s',
                        attempt,
                        _GOTO_RETRIES,
                        err_str.splitlines()[0],
                    )
                    if 'ERR_NAME_NOT_RESOLVED' in err_str:
                        _log_dns_status(cur)
                    if attempt < _GOTO_RETRIES:
                        time.sleep(_GOTO_RETRY_DELAY)
            if not loaded:
                break
            try:
                page.wait_for_selector(_LIST_LOT_SELECTOR, timeout=15000)
            except PWTimeout:
                try:
                    title = page.title()
                except Exception:
                    title = ''
                logger.warning('  ⏱ Карточки не появились за 15с на стр. %d (title=%r, url=%s)', pnum, title, page.url)
            page.evaluate('window.scrollTo(0, document.body.scrollHeight)')
            time.sleep(delay)
            stubs, ids = _parse_list_page(page.content(), base)
            if not stubs and (not ids):
                logger.warning('  ⚠️ На стр. %d не найдено лотов — остановка пагинации', pnum)
                break
            seen.update(ids)
            page_new = 0
            for s in stubs:
                lot_id = s['Лот']
                if lot_id in proc:
                    continue
                is_new = str(lot_id) not in existing_ids
                # FIX: существующие лоты не отбрасываем — иначе upsert до них не доходит
                # и цена/дата не обновляются. Отсекаем только если режим отключён.
                if not refresh_existing and not is_new:
                    continue
                collected.append(s)
                proc.add(lot_id)
                page_new += 1 if is_new else 0
            logger.info('  ✅ На странице %d лотов, новых: %d (refresh_existing=%s)', len(stubs), page_new, refresh_existing)
            next_url = _find_next_page_url(page, base, pnum + 1)
            if not next_url:
                logger.info('  🔚 Конец пагинации')
                break
            cur = next_url
    logger.info('✅ Собрано заготовок: %d, всего ID: %d', len(collected), len(seen))
    return (collected, seen)


def _enrich_lots_on_page(page, lots: list, base: str, timeout: int) -> None:
    for lot in lots:
        url = lot.get('Ссылка', '')
        if not url or url == '—':
            continue
        try:
            page.goto(url, timeout=timeout, wait_until='domcontentloaded')
            time.sleep(2)
            det = parse_lot_detail(page.content(), base)
            for k, v in det.items():
                if v and v not in ('—', '') and (k != 'Фото' or lot.get('Фото') in ('—', '', None)):
                    lot[k] = v
            logger.info(
                '    🔍 Лот %s | адрес=%.40s | ЭТП=%s | площ=%s | тип=%s',
                lot['Лот'],
                lot.get('Адрес', '—'),
                'да' if lot.get('Площадка') not in ('—', '') else 'нет',
                lot.get('Площ', '—'),
                lot.get('ТипИм', '—'),
            )
            time.sleep(1)
        except Exception as e:
            logger.warning('    ⚠️ Ошибка детального парсинга %s: %s', lot.get('Лот'), e)


def collect_lot_stubs(
    base_urls: list,
    existing_lot_ids: set,
    config_path: str | None = None,
    max_pages: Optional[int] = None,
):
    cfg = _load_parser_config(config_path)
    refresh = cfg.get('refresh_existing', True)
    BASE = cfg['base_url']
    MAXP = max_pages if max_pages is not None else cfg['max_pages']
    TO, DEL = (cfg['playwright_timeout'], cfg['page_delay'])
    with sync_playwright() as p:
        ctx = _launch_torgi_context(p)
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.add_init_script(_STEALTH_INIT)
            return _collect_lot_stubs_on_page(page, base_urls, existing_lot_ids, BASE, MAXP, TO, DEL, refresh_existing=refresh)
        finally:
            _close_torgi_context(ctx)


def enrich_lots_with_detail(lots: list, config_path: str | None = None) -> None:
    if not lots:
        return
    cfg = _load_parser_config(config_path)
    BASE, TO = (cfg['base_url'], cfg['playwright_timeout'])
    with sync_playwright() as p:
        ctx = _launch_torgi_context(p)
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.add_init_script(_STEALTH_INIT)
            _enrich_lots_on_page(page, lots, BASE, TO)
        finally:
            _close_torgi_context(ctx)


def collect_new_lots(
    base_urls: list,
    existing_lot_ids: set,
    config_path: str | None = None,
    fetch_detail: bool = True,
):
    cfg = _load_parser_config(config_path)
    BASE = cfg['base_url']
    MAXP = cfg['max_pages']
    TO, DEL = (cfg['playwright_timeout'], cfg['page_delay'])
    refresh = cfg.get('refresh_existing', True)
    existing_ids = {str(x) for x in (existing_lot_ids or ())}
    stubs, seen = ([], set())
    headless = True
    try:
        import os
        if os.environ.get('TORGI_HEADLESS') == '0':
            headless = False
    except Exception:
        pass
    with sync_playwright() as p:
        ctx = None
        try:
            ctx = _launch_torgi_context(p, headless=headless, use_profile=True)
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.add_init_script(_STEALTH_INIT)
            stubs, seen = _collect_lot_stubs_on_page(page, base_urls, existing_lot_ids, BASE, MAXP, TO, DEL, refresh_existing=refresh)
            if not seen:
                rules = _build_host_resolver_rules(base_urls + [BASE])
                logger.warning(
                    '⚠️ Сбор не нашёл лотов — fallback без профиля (headless=False, dns_rules=%s)...',
                    rules or 'системный',
                )
                _close_torgi_context(ctx)
                ctx = _launch_torgi_context(p, headless=False, use_profile=False, host_resolver_rules=rules)
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                page.add_init_script(_STEALTH_INIT)
                stubs, seen = _collect_lot_stubs_on_page(page, base_urls, existing_lot_ids, BASE, MAXP, TO, DEL, refresh_existing=refresh)
            # Детальную карточку тянем только для новых лотов: у существующих
            # достаточно обновить Цена/Дата/Sm2 из листинга через upsert.
            fresh = [s for s in stubs if str(s.get('Лот')) not in existing_ids]
            if fresh and fetch_detail:
                logger.info('Детальный парсинг новых лотов: %d из %d', len(fresh), len(stubs))
                _enrich_lots_on_page(page, fresh, BASE, TO)
        except Exception as e:
            logger.error('Ошибка в collect_new_lots: %s', e)
        finally:
            if ctx is not None:
                _close_torgi_context(ctx)
    logger.info('✅ collect_new_lots: %d заготовок (новых %d), всего встречено ID: %d', len(stubs), len([s for s in stubs if str(s.get('Лот')) not in existing_ids]), len(seen))
    return (stubs, seen)
