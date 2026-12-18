import asyncio
import io
import time
from contextlib import suppress

from telegram import InputFile
from telegram.error import (
    BadRequest,
    Conflict,
    InvalidToken,
    NetworkError,
    RetryAfter,
    TelegramError,
)

from yia.cluster.hub import Hosts
from yia.core.models import SessionKey

from .buttons import Buttons
from .help import help_page
from .host import HostCommands


def address(key):
    chat, _, topic = key.external_id.partition(":")
    return dict(chat_id=int(chat), message_thread_id=int(topic) if topic and topic != "1" else None)


def has_button(query):
    markup = query.message.reply_markup
    return markup and any(
        button.callback_data == query.data for row in markup.inline_keyboard for button in row
    )


class TelegramAdapter(HostCommands):
    def __init__(self, bot, settings, service, router):
        super().__init__(settings, service, router)
        self.bot = bot
        self.buttons = Buttons()
        self.background = []
        self.hosts = Hosts(self)
        self.current = None
        self.last_poll = time.monotonic()

    async def choose(self, key, user, text, choices):
        return await self.buttons.choose(
            key,
            user,
            choices,
            self.settings.timeout,
            lambda markup: self.send(key, text, reply_markup=markup, disable_web_page_preview=True),
        )

    async def cancel_buttons(self, key):
        self.buttons.cancel(key)

    async def document(self, key, text):
        await self.bot.send_document(
            **address(key), document=InputFile(io.BytesIO(text.encode()), filename="yia.md")
        )

    async def send(self, key, text, **kwargs):
        return await self.bot.send_message(**address(key), text=text, parse_mode=None, **kwargs)

    async def send_models(self, key, user, text, names):
        markup = self.buttons.model_menu(key, user, names, self.settings.timeout)
        await self.send(key, text, reply_markup=markup)

    async def dismiss_model_menu(self, query):
        with suppress(TelegramError):
            await query.answer()
            await query.edit_message_reply_markup(reply_markup=None)

    async def show_help(self, key, user, topic, query=None):
        if query:
            if not self.hosts.accepts_topic(key) or not has_button(query):
                await query.answer("사용할 수 없는 도움말 버튼이에요.")
                return
            await query.answer()
        page = help_page(
            topic,
            username=self.bot.username,
            group=key.external_id != str(user),
            can_pair=self.hosts.can_pair(key, user),
            auto=self.settings.mode == "auto",
        )
        if query is None:
            await self.send(key, **page)
            return
        try:
            await query.edit_message_text(**page)
        except BadRequest as exc:
            # A double tap can request the same edit twice.
            if "message is not modified" not in str(exc).lower():
                raise

    async def dispatch(self, update):
        if self.current and not self.current():
            return
        user = update.effective_user
        if not user or user.id not in self.settings.users or user.is_bot:
            return
        query = update.callback_query
        msg = query.message if query else update.message
        if not msg or not getattr(msg, "text", None):
            return
        group = msg.chat.type == "supergroup"
        if group:
            if msg.chat.id != self.settings.group:
                return
            topic = msg.message_thread_id if msg.is_topic_message and msg.message_thread_id else 1
            key = SessionKey("telegram", f"{msg.chat.id}:{topic}")
        elif msg.chat.type == "private" and msg.chat.id == user.id:
            key = SessionKey("telegram", str(msg.chat.id))
        else:
            return
        if query:
            if (query.data or "").startswith("help:"):
                await self.show_help(key, user.id, query.data.removeprefix("help:"), query)
            elif (query.data or "").startswith("model:"):
                if has_button(query) and (
                    name := self.buttons.take_model(key, user.id, query.data)
                ):
                    self.spawn(self.dismiss_model_menu(query))
                    await self.hosts.dispatch(key, user.id, "model", name)
                else:
                    await query.answer("만료되었거나 권한이 없어요. /model 로 다시 선택하세요.")
            else:
                await self.buttons.handle(query, key, user.id)
            return
        text = msg.text.strip()
        command, args = "", ""
        if text.startswith("/"):
            head, *rest = text[1:].split(maxsplit=1) or [""]
            command, _, target = head.partition("@")
            if group and not target:
                return
            if target and target.lower() != self.bot.username.lower():
                return
            args = rest[0].strip() if rest else ""
        await self.hosts.dispatch(key, user.id, command, args if command else text)

    async def poll(self, shutdown):
        replica = self.hosts.replica
        offset = replica.offset() if replica else None
        try:
            async with self.bot:
                await self.hosts.start()
                workers = [asyncio.create_task(job(shutdown)) for job in self.background]
                try:
                    while not shutdown.is_set() and (not self.current or self.current()):
                        try:
                            updates = await self.bot.get_updates(
                                offset=offset,
                                timeout=5,
                                allowed_updates=("message", "callback_query"),
                            )
                        except (NetworkError, RetryAfter) as exc:
                            delay = getattr(exc, "retry_after", 3)
                            seconds = (
                                delay.total_seconds() if hasattr(delay, "total_seconds") else delay
                            )
                            try:
                                await asyncio.wait_for(shutdown.wait(), seconds)
                            except TimeoutError:
                                pass
                            continue
                        self.last_poll = time.monotonic()
                        if self.current and not self.current():
                            break
                        if updates and replica:
                            replica.received(updates[-1].update_id + 1)
                            await self.hosts.replicate()
                        for update in updates:
                            self.spawn(self.dispatch(update))
                            offset = update.update_id + 1
                finally:
                    self.buttons.cancel()
                    await self.hosts.close()
                    for worker in workers:
                        worker.cancel()
                    await asyncio.gather(*workers, return_exceptions=True)
                    await self.service.stop_all()
                    tasks = list(self.tasks)
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
            return 0
        except Conflict:
            return 3
        except InvalidToken:
            return 2
