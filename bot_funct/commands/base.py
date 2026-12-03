from __future__ import annotations
from dataclasses import dataclass, field
from typing import Callable, Protocol, Dict, Any

class Responder(Protocol):
    def send(self, text: str, chat_id: str | int | None = None) -> None: ...

@dataclass
class Ctx:
    db_path: str
    config_path: str
    respond: Responder
    args: list[str]
    chat_id: str | int | None = None
    extras: Dict[str, Any] = field(default_factory=dict)

CommandFn = Callable[[Ctx], None]
_REGISTRY: dict[str, CommandFn] = {}

def command(name: str):
    def deco(fn: CommandFn) -> CommandFn:
        _REGISTRY[name] = fn
        return fn
    return deco

def dispatch(cmd: str, ctx: Ctx) -> None:
    fn = _REGISTRY.get(cmd)
    if fn is None:
        ctx.respond.send(f"❓ Неизвестная команда: `/{cmd}`\nВведите `/help` для списка команд.", ctx.chat_id)
        return
    try:
        fn(ctx)
    except Exception as e:
        import logging
        logging.getLogger(__name__).error("Command error", exc_info=True)
        ctx.respond.send(f"❌ Ошибка `{cmd}`: {e}", ctx.chat_id)
