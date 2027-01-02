"""Синее меню команд и старые точки входа (команда и кнопка нижней клавиатуры)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from aiogram.filters import Command
from bot.handlers import pending, send_brief
from bot.keyboards import BTN_PENDING, BTN_SEND_BRIEF
from bot.menu import bot_commands


def test_menu_has_three_commands() -> None:
    assert [c.command for c in bot_commands()] == ["menu", "help", "cancel"]
    assert all(c.description for c in bot_commands())


def _entry_targets(router: Any) -> list[Any]:
    """Развернуть `or_f(...)` первого message-хендлера в список фильтров-целей."""
    or_filter = router.message.handlers[0].filters[0].callback
    return [target.callback for target in or_filter.targets]


def _entry_command(targets: list[Any]) -> tuple[Any, ...]:
    for target in targets:
        if isinstance(target, Command):
            return tuple(target.commands)
    return ()


def _entry_button_filter(targets: list[Any]) -> Any:
    return next(t for t in targets if not isinstance(t, Command))


def test_send_brief_entry_matches_command_and_button() -> None:
    targets = _entry_targets(send_brief.router)
    assert _entry_command(targets) == ("send_brief",)
    button = _entry_button_filter(targets)
    assert bool(button(SimpleNamespace(text=BTN_SEND_BRIEF))) is True
    assert bool(button(SimpleNamespace(text="что-то другое"))) is False


def test_pending_entry_matches_command_and_button() -> None:
    targets = _entry_targets(pending.router)
    assert _entry_command(targets) == ("pending",)
    button = _entry_button_filter(targets)
    assert bool(button(SimpleNamespace(text=BTN_PENDING))) is True
    assert bool(button(SimpleNamespace(text="что-то другое"))) is False
