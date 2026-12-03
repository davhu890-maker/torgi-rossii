import threading
from pathlib import Path
from .base import command, Ctx
from paths import RUN_FLAG_PATH, STOP_FLAG_PATH
from utils import try_acquire_run_flag

@command('help')
def cmd_help(ctx: Ctx) -> None:
    text = """📋 **Список команд**
─────────────────────
`/help` — эта справка
`/status` — лоты по стадиям обработки
`/stats` — статистика БД
`/actual [limit]` — выгрузить актуальные лоты

**Управление лотами:**
`/hide <id>` — скрыть лот навсегда (через пробел можно несколько)
`/unhide <id>` — вернуть лот в обработку
`/send <id>` — принудительно отправить лот

**Управление запуском:**
`/run` — полный цикл обработки
`/stop` — остановить процесс

**Настройки:**
`/config`, `/config steps`, `/config set SECTION KEY VALUE`
`/filter`, `/filter set KEY VALUE`"""
    ctx.respond.send(text, ctx.chat_id)

@command('stop')
def cmd_stop(ctx: Ctx) -> None:
    Path(STOP_FLAG_PATH).touch()
    ctx.respond.send("🛑 Запрос на остановку принят.", ctx.chat_id)

@command('run')
def cmd_run(ctx: Ctx) -> None:
    if not try_acquire_run_flag(RUN_FLAG_PATH):
        ctx.respond.send("⚠️ Цикл уже запущен. Дождитесь завершения.", ctx.chat_id)
        return

    flags_str = ' '.join(ctx.args) if ctx.args else '(без флагов)'
    ctx.respond.send(f"🚀 Запускаю цикл... флаги: `{flags_str}`", ctx.chat_id)

    on_run = ctx.extras.get('on_run')
    if on_run:
        def _run_in_thread():
            try:
                on_run(ctx.args)
                ctx.respond.send("✅ Цикл завершён.", ctx.chat_id)
            except Exception as e:
                ctx.respond.send(f"❌ Ошибка цикла: `{e}`", ctx.chat_id)
            finally:
                Path(RUN_FLAG_PATH).unlink(missing_ok=True)
        threading.Thread(target=_run_in_thread, daemon=True, name='run_cycle').start()
    else:
        ctx.respond.send("Флаг запуска на следующий цикл установлен.", ctx.chat_id)
