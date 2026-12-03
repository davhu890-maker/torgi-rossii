from .base import command, Ctx
from utils import AppConfig

_STEP_LABELS = {
    'step1_enabled': 'Шаг 1: сбор лотов',
    'step2_nspd_enabled': 'Шаг 2: кадастр (nspd.gov.ru)',
    'step3_filter_enabled': 'Шаг 3: фильтрация (тип/секция/цена/расстояние)',
    'step4_market_enabled': 'Шаг 4: рыночная оценка (ЦИАН/Яндекс/Авито)',
    'step5_enabled': 'Шаг 5: отправка в MAX'
}

_SAFE_SECTIONS = {'STEPS', 'FILTER', 'PARSER'}
_SECRET_KEYS = {'token', 'api_base', 'sent_db'}

@command('config')
def cmd_config(ctx: Ctx) -> None:
    cfg = AppConfig.get(ctx.config_path)
    
    if not ctx.args:
        lines = [f"⚙️ **Конфиг**\n"]
        for section in _SAFE_SECTIONS:
            if not cfg.has_section(section): continue
            lines.append(f"**[{section}]**")
            for k, v in cfg.items(section):
                val = '***' if k in _SECRET_KEYS else v
                lines.append(f"  `{k}` = `{val}`")
            lines.append("")
        ctx.respond.send("\n".join(lines), ctx.chat_id)
        return

    sub = ctx.args[0].lower()
    if sub == 'steps':
        if len(ctx.args) == 1:
            lines = ["⚙️ **Шаги обработки**\n"]
            for key, label in _STEP_LABELS.items():
                icon = '✅' if cfg.getboolean('STEPS', key, fallback=True) else '❌'
                lines.append(f"{icon} `{key}` — {label}")
            ctx.respond.send("\n".join(lines), ctx.chat_id)
        elif len(ctx.args) == 3:
            key, onoff = ctx.args[1].lower(), ctx.args[2].lower()
            if key not in _STEP_LABELS:
                ctx.respond.send(f"❌ Неизвестный шаг: `{key}`", ctx.chat_id)
                return
            new_val = onoff in ('on', '1', 'true', 'да')
            AppConfig.write('STEPS', key, str(new_val))
            ctx.respond.send(f"{'✅' if new_val else '❌'} Шаг `{key}` {'включён' if new_val else 'выключен'}.", ctx.chat_id)
            
    elif sub == 'set' and len(ctx.args) >= 4:
        sec, key, val = ctx.args[1].upper(), ctx.args[2].lower(), " ".join(ctx.args[3:])
        if sec not in _SAFE_SECTIONS or key in _SECRET_KEYS:
            ctx.respond.send(f"❌ Редактирование `{sec}`/`{key}` запрещено.", ctx.chat_id)
            return
        AppConfig.write(sec, key, val)
        ctx.respond.send(f"✅ Сохранено: `[{sec}]` `{key}` = `{val}`", ctx.chat_id)
    else:
        ctx.respond.send("❌ Неверный формат команды /config", ctx.chat_id)

@command('filter')
def cmd_filter(ctx: Ctx) -> None:
    cfg = AppConfig.get(ctx.config_path)
    if not ctx.args:
        lines = ["🔽 **Настройки фильтра** `[FILTER]`\n"]
        if cfg.has_section('FILTER'):
            for k, v in cfg.items('FILTER'):
                lines.append(f"  `{k}` = `{v}`")
        ctx.respond.send("\n".join(lines), ctx.chat_id)
        return

    if ctx.args[0].lower() == 'set' and len(ctx.args) >= 3:
        key, val = ctx.args[1].lower(), " ".join(ctx.args[2:])
        AppConfig.write('FILTER', key, val)
        ctx.respond.send(f"✅ `[FILTER]` `{key}` → `{val}`", ctx.chat_id)
