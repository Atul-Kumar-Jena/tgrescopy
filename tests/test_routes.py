"""Every callback name emitted by a keyboard must have a route, or a button would silently do nothing."""

from pyrogram.types import InlineKeyboardMarkup

from tgvault import ui
from tgvault.bot import Handlers
from tgvault.db import ChatRow
from tgvault.ui import decode

CHAT = ChatRow(id=3, chat_id=-100, title="T", username=None, chat_type="channel")


def all_keyboards() -> list[InlineKeyboardMarkup]:
    return [
        ui.main_menu(True),
        ui.main_menu(False),
        ui.channels_kb([CHAT]),
        ui.channel_panel_kb(3),
        ui.browse_kb(3, "all", 0, 10, True),
        ui.size_picker_kb(3, "all"),
        ui.confirm_kb(3, "all", "n", 10),
        ui.job_kb(1, True),
        ui.job_kb(1, False),
        ui.jobs_list_kb([]),
        ui.logout_confirm_kb(),
        ui.back_to_menu_kb(),
    ]


def test_every_button_callback_has_a_route():
    handlers = Handlers.__new__(Handlers)  # routes are built in __init__; build them without an App
    Handlers.__init__(handlers, app=None)  # type: ignore[arg-type]

    used = set()
    for markup in all_keyboards():
        for row in markup.inline_keyboard:
            for button in row:
                used.add(decode(button.callback_data).name)

    missing = used - set(handlers._routes)
    assert not missing, f"Buttons without a handler: {missing}"
