import asyncio
import secrets
import time
from dataclasses import dataclass

from telegram import InlineKeyboardButton, InlineKeyboardMarkup


@dataclass
class Pending:
    key: object
    user: int
    options: set[str]
    future: asyncio.Future
    expires: float


@dataclass
class ModelMenu:
    user: int
    choices: dict[str, str]
    expires: float


class Buttons:
    """One-use, owner- and conversation-bound tickets. Nothing survives a restart."""

    def __init__(self):
        self.pending = {}
        self.models = {}

    def model_menu(self, key, user, names, seconds):
        # Unlike an approval, this menu must not hold a conversation or worker request open.
        choices = {f"model:{secrets.token_urlsafe(12)}": name for name in [*names, "default"]}
        self.models[key] = ModelMenu(user, choices, time.monotonic() + seconds)
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(
                        "기본값 복구" if name == "default" else name, callback_data=token
                    )
                ]
                for token, name in choices.items()
            ]
        )

    def take_model(self, key, user, token):
        menu = self.models.get(key)
        if menu and menu.user == user and menu.expires > time.monotonic() and token in menu.choices:
            del self.models[key]
            return menu.choices[token]
        return None

    async def choose(self, key, user, choices, seconds, send):
        token = secrets.token_urlsafe(12)
        future = asyncio.get_running_loop().create_future()
        self.pending[token] = Pending(key, user, set(choices), future, time.monotonic() + seconds)
        keyboard = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(label, callback_data=f"{token}:{value}")
                    for value, label in choices.items()
                ]
            ]
        )
        message = None
        try:
            async with asyncio.timeout(seconds):
                message = await send(keyboard)
                return await future
        except TimeoutError:
            return None
        finally:
            self.pending.pop(token, None)
            if message:
                try:
                    await message.edit_reply_markup(reply_markup=None)
                except Exception:
                    pass

    async def handle(self, query, key, user):
        token, _, value = (query.data or "").partition(":")
        item = self.pending.get(token)
        if (
            item
            and item.key == key
            and item.user == user
            and value in item.options
            and not item.future.done()
            and item.expires > time.monotonic()
        ):
            item.future.set_result(value)
            await query.answer()
        else:
            await query.answer("만료되었거나 권한이 없어요.")

    def cancel(self, key=None):
        if key is None:
            self.models.clear()
        else:
            self.models.pop(key, None)
        for item in list(self.pending.values()):
            if (key is None or item.key == key) and not item.future.done():
                item.future.set_result(None)
