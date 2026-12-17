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


class Buttons:
    """One-use, owner- and conversation-bound tickets. Nothing survives a restart."""

    def __init__(self):
        self.pending = {}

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
        for item in list(self.pending.values()):
            if (key is None or item.key == key) and not item.future.done():
                item.future.set_result(None)
