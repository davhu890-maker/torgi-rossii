import sqlite3
import time
from .base import command, Ctx

_INDEX_LABELS = {'0': '📥 Только собраны', '1': '🔄 Ожидают НСПД', '2': '🔄 Ожидают оценки', '3': '🔄 Готовы к отправке', '4': '✅ Прошли оценку', '5': '📨 Отправлены'}

@command('status')
def cmd_status(ctx: Ctx) -> None:
    with sqlite3.connect(ctx.db_path) as conn:
        total = conn.execute("SELECT COUNT(*) FROM lots").fetchone()[0]
        rows = conn.execute("SELECT Индекс, COUNT(*) FROM lots WHERE Скрыт=0 OR Скрыт IS NULL GROUP BY Индекс ORDER BY Индекс").fetchall()
    
    lines = [f"📊 **Статус лотов** (всего в БД: {total})\n─────────────────────"]
    for idx, cnt in rows:
        lines.append(f"  {_INDEX_LABELS.get(str(idx), f'Индекс {idx}')}: **{cnt}**")
    ctx.respond.send("\n".join(lines), ctx.chat_id)

@command('stats')
def cmd_stats(ctx: Ctx) -> None:
    from utils import parse_price
    try:
        with sqlite3.connect(ctx.db_path) as conn:
            total = conn.execute("SELECT COUNT(*) FROM lots").fetchone()[0]
            visible = conn.execute("SELECT COUNT(*) FROM lots WHERE Скрыт=0 OR Скрыт IS NULL").fetchone()[0]
            hidden = conn.execute("SELECT COUNT(*) FROM lots WHERE Скрыт=1").fetchone()[0]
            sections = conn.execute("SELECT Секция, COUNT(*) FROM lots WHERE Скрыт=0 OR Скрыт IS NULL GROUP BY Секция ORDER BY COUNT(*) DESC LIMIT 10").fetchall()
            last = conn.execute("SELECT id, Адрес, Цена, created_at FROM lots ORDER BY created_at DESC LIMIT 3").fetchall()
    except sqlite3.Error as e:
        ctx.respond.send(f'❌ Ошибка БД: `{e}`', ctx.chat_id)
        return
        
    lines = ['📈 **Статистика БД**\n', f'  Всего лотов:       **{total}**', f'  Активных:          **{visible}**', f'  Скрытых:           **{hidden}**', '', '**По секциям:**']
    for sec, cnt in sections:
        lines.append(f'  {sec or "—"}: {cnt}')
    if last:
        lines.append('\n**Последние добавленные:**')
        for lot_id, addr, price, created in last:
            lines.append(f'  #{lot_id} — {(addr or "—")[:40]} — {price}')
    ctx.respond.send("\n".join(lines), ctx.chat_id)

@command('actual')
def cmd_actual(ctx: Ctx) -> None:
    limit = int(ctx.args[0]) if ctx.args and ctx.args[0].isdigit() else None
    
    from database import get_lots_by_index
    from lot_filter import load_filter_config, filter_lots
    from max_sender import format_lot_message
    
    lots = []
    seen = set()
    for idx in ('4', '3', '2', '1'):
        for lot in get_lots_by_index(idx, ctx.db_path):
            lid = lot.get('Лот') or lot.get('id')
            if lid not in seen:
                seen.add(lid)
                lots.append(lot)
                
    filtered = filter_lots(lots, load_filter_config(ctx.config_path))
    filtered.sort(key=lambda l: l.get('created_at') or '', reverse=True)
    if limit: filtered = filtered[:limit]
    
    if not filtered:
        ctx.respond.send("ℹ️ Нет актуальных лотов.", ctx.chat_id)
        return
        
    ctx.respond.send(f"📦 Отправляю **{len(filtered)}** актуальных лотов...", ctx.chat_id)
    
    for lot in filtered:
        text = format_lot_message(lot, lot.get('_market'))
        photo = lot.get('Фото')
        if photo and str(photo).startswith('http'):
            ctx.respond.send(f"[Фото]({photo})\n\n{text}", ctx.chat_id)
        else:
            ctx.respond.send(text, ctx.chat_id)
        time.sleep(1.5)

@command('send')
def cmd_send(ctx: Ctx) -> None:
    if not ctx.args:
        ctx.respond.send("❌ Укажите ID лота: `/send 1234567`", ctx.chat_id)
        return
    
    lot_id = ctx.args[0].strip()
    from database import get_lot_by_id
    from max_sender import MaxSender, load_config
    
    lot = get_lot_by_id(lot_id, ctx.db_path)
    if not lot:
        ctx.respond.send(f"❌ Лот {lot_id} не найден", ctx.chat_id)
        return
        
    sender = MaxSender(load_config(ctx.config_path))
    ok = sender.send_lot(lot)
    if ok:
        # FIX: после успешной отправки фиксируем индекс 5 (отправлено)
        from database import update_lot_index
        update_lot_index(lot_id, '5', ctx.db_path)
    ctx.respond.send(f"{'✅' if ok else '❌'} Лот {lot_id} {'отправлен' if ok else 'не удалось отправить'}", ctx.chat_id)

def _visibility(ctx: Ctx, hidden: bool):
    if not ctx.args:
        cmd = "/hide" if hidden else "/unhide"
        ctx.respond.send(f"❌ Укажите номер: `{cmd} 1234567`", ctx.chat_id)
        return
        
    from database import set_lot_hidden_manual, get_lot_by_id
    ok_ids, not_found = [], []
    for raw_id in ctx.args:
        lot_id = raw_id.strip()
        lot = get_lot_by_id(lot_id, ctx.db_path)
        if lot and set_lot_hidden_manual(lot_id, hidden, ctx.db_path):
            ok_ids.append((lot_id, (lot.get('Адрес') or lot.get('Улица') or '—')[:40]))
        else:
            not_found.append(lot_id)
            
    lines = []
    if ok_ids:
        lines.append(f"{'🙈 Скрыто' if hidden else '👁 Возвращено'}: **{len(ok_ids)}**")
        for lid, addr in ok_ids: lines.append(f"  • `{lid}` — {addr}")
    if not_found:
        lines.append(f"❌ Не найдены: {', '.join(not_found)}")
        
    ctx.respond.send("\n".join(lines), ctx.chat_id)

@command('hide')
def cmd_hide(ctx: Ctx) -> None:
    _visibility(ctx, True)

@command('unhide')
def cmd_unhide(ctx: Ctx) -> None:
    _visibility(ctx, False)
