from dataclasses import replace
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

from conftest import message
from telegram.error import BadRequest


async def ask(app, text, **kwargs):
    await app.ui.dispatch(message(text, **kwargs))
    return app.bot.send_message.await_args.kwargs


def click(page, data, **kwargs):
    event = message(page["text"], **kwargs)
    event.message.reply_markup = page["reply_markup"]
    event.callback_query = NS(
        message=event.message, data=data, answer=AsyncMock(), edit_message_text=AsyncMock()
    )
    return event


def snippets(page):
    return {
        page["text"][entity.offset : entity.offset + entity.length]
        for entity in page["entities"]
        if entity.type == "code"
    }


async def test_help_available_without_selected_server(app):
    assert "/help" in (await ask(app, "/start"))["text"]
    app.store.set_state("host:100", "offline")
    home = await ask(app, "/help")
    assert snippets(home) >= {
        "/start",
        "/help",
        "/status",
        "/usage",
        "/use",
        "/model",
        "/new",
        "/undo",
        "/clean",
        "/compact",
        "/remember",
        "/memory",
        "/forget",
        "/hosts",
        "/host",
        "/wake",
        "/projects",
        "/work",
        "/bind",
        "/unbind",
        "/jobs",
        "/job",
        "/remind",
        "/stop",
        "/panic",
    }
    assert "/pair" not in home["text"]
    assert app.store.state("host:100") == "offline"
    assert not app.fake.history and not app.ui.buttons.pending


async def test_help_menu_edits_one_message_without_executing_commands(app):
    home = await ask(app, "/help")
    buttons = [button for row in home["reply_markup"].inline_keyboard for button in row]
    assert len(buttons) == 6
    for button in buttons:
        event = click(home, button.callback_data)
        await app.ui.dispatch(event)
        event.callback_query.answer.assert_awaited_once()
        detail = event.callback_query.edit_message_text.await_args.kwargs
        assert button.text in detail["text"]
        back = click(detail, detail["reply_markup"].inline_keyboard[0][0].callback_data)
        await app.ui.dispatch(back)
        assert back.callback_query.edit_message_text.await_args.kwargs["text"] == home["text"]
    app.bot.send_message.assert_awaited_once()
    assert not app.service.paused and not app.store.jobs() and not app.fake.history


async def test_help_topics_examples_and_fallback(app):
    page = await ask(app, "/help jobs")
    jobs = page["text"]
    assert '/job add morning "0 8 * * 1-5" 오늘의 뉴스 요약' in snippets(page)
    assert "/remind 18:00" in jobs and "/job rm morning" in jobs
    assert (await ask(app, "/help 예약"))["text"] == jobs
    assert (await ask(app, "/help /remind"))["text"] == jobs
    host = (await ask(app, "/help host"))["text"]
    assert "/host " in host and ".venv/bin/yia doctor" in host and "/doctor" not in host
    assert "/wake linux1" in (await ask(app, "/help wake"))["text"]
    assert "/remember " in (await ask(app, "/help memory"))["text"]
    assert {"/clean", "/clean 7"} <= snippets(await ask(app, "/help clean"))
    models = (await ask(app, "/help model"))["text"]
    assert "/model sonnet" in models and "/model default" in models
    assert "/help" in (await ask(app, "/help unknown"))["text"]
    assert "/help" in (await ask(app, "/unknown"))["text"]
    assert not app.fake.history


async def test_help_respects_owner_chat_and_group_target(app):
    app.ui.settings = replace(app.settings, mode="hub", pair_owner=100, group=-123, notify="-123:7")
    app.ui.hosts.pairing = object()
    for event in (
        message("/help", 999, 999),
        message("/help", chat=-123, topic=5),
        message("/help@other_bot", chat=-123, topic=5),
        message("/help@yia_bot", chat=-123, topic=7),
        message("/help@yia_bot", chat=-123, topic=1),
    ):
        await app.ui.dispatch(event)
    app.bot.send_message.assert_not_awaited()
    assert "/pair" in (await ask(app, "/help host"))["text"]
    assert "/pair" not in (await ask(app, "/help host", user=101, chat=101))["text"]
    group = await ask(app, "/help@yia_bot host", chat=-123, topic=5)
    assert group["message_thread_id"] == 5
    assert "/host@yia_bot" in group["text"] and "/pair" not in group["text"]
    work = await ask(app, "/help@yia_bot work", chat=-123, topic=5)
    assert "/bind@yia_bot notes-app" in work["text"]
    assert "/work@" not in work["text"]
    assert "/work notes-app 로그인 테스트 추가해줘" in snippets(await ask(app, "/help work"))


async def test_help_callback_cannot_replace_approval_message(app):
    home = await ask(app, "/help")
    data = home["reply_markup"].inline_keyboard[0][0].callback_data
    event = click({"text": "승인 요청", "reply_markup": None}, data)
    await app.ui.dispatch(event)
    event.callback_query.answer.assert_awaited_once()
    event.callback_query.edit_message_text.assert_not_awaited()


async def test_help_double_tap_and_unauthorized_click(app):
    home = await ask(app, "/help")
    data = home["reply_markup"].inline_keyboard[0][0].callback_data
    invalid = click(home, data, user=999)
    await app.ui.dispatch(invalid)
    invalid.callback_query.edit_message_text.assert_not_awaited()
    duplicate = click(home, data)
    duplicate.callback_query.edit_message_text.side_effect = BadRequest("Message is not modified")
    await app.ui.dispatch(duplicate)
    duplicate.callback_query.answer.assert_awaited_once()
    duplicate.callback_query.edit_message_text.assert_awaited_once()
