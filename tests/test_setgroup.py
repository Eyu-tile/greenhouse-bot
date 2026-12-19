"""The owner picks the staff group from inside Telegram with /setgroup (no chat id to copy)."""
from __future__ import annotations

from bot import STAFF_GROUP_KEY, build_app
from tests.test_flow import CUSTOMER, STAFF, Harness

GROUP = -1009990001
OTHER_GROUP = -1009990002


async def test_owner_sets_the_staff_group_and_it_works_at_once(tmp_path):
    async with Harness(tmp_path, kitchen_chat_id=None, support_chat_id=None) as h:
        await h.say("/setgroup", user=CUSTOMER, chat_id=OTHER_GROUP)  # not the owner
        assert "Only the owner" in h.last(OTHER_GROUP).text
        await h.say("/setgroup", user=STAFF)  # in a private chat
        assert "inside your staff group" in h.last(STAFF["id"]).text
        assert h.bot.cfg.kitchen_chat_id is None

        await h.say("/setgroup", user=STAFF, chat_id=GROUP)
        assert "staff group" in h.last(GROUP).text
        assert h.bot.cfg.kitchen_chat_id == GROUP == h.bot.cfg.support_chat_id
        assert h.bot.store.get_setting(STAFF_GROUP_KEY) == str(GROUP)

        # customer hand-off reaches the new group, and a reply there reaches the customer
        await h.say("/start")
        await h.press("Talk to us")
        await h.say("Do you deliver to Hermata?")
        relayed = h.last(GROUP)
        assert "Hermata" in relayed.text
        await h.say("Yes we do", user=STAFF, chat_id=GROUP, reply_to=relayed.message_id)
        assert "Yes we do" in h.last().text

        # after a restart the saved group wins over the (wrong) STAFF_CHAT_ID setting
        again = build_app(h.cfg, request=h.fake, sync_menu=False)
        assert again.bot_data["restaurant_bot"].cfg.kitchen_chat_id == GROUP


async def test_group_commands_are_logged_without_what_people_write(tmp_path, caplog):
    caplog.set_level("INFO", logger="greenhouse-bot")
    async with Harness(tmp_path, kitchen_chat_id=None, support_chat_id=None) as h:
        await h.say("/setgroup@greenhouse_test_bot please", user=STAFF, chat_id=GROUP)
        await h.say("hello team, call 0911", user=STAFF, chat_id=GROUP)
    lines = [r.getMessage() for r in caplog.records if r.name == "greenhouse-bot"]
    assert f"command /setgroup@greenhouse_test_bot in supergroup {GROUP}" in lines
    assert not any("0911" in line or "please" in line for line in lines)


async def test_staff_group_is_followed_when_it_becomes_a_supergroup(tmp_path):
    """Telegram gives a group a new id when it is upgraded (for example when an admin is added)."""
    basic, upgraded = -5550001, -1005550001
    async with Harness(tmp_path, kitchen_chat_id=None, support_chat_id=None) as h:
        await h.say("/setgroup", user=STAFF, chat_id=basic)
        n, msg = h._msg(basic, STAFF, migrate_to_chat_id=upgraded)
        await h._process({"update_id": n, "message": msg})
        assert h.bot.cfg.kitchen_chat_id == upgraded == h.bot.cfg.support_chat_id
        assert h.bot.store.get_setting(STAFF_GROUP_KEY) == str(upgraded)
        # an upgrade notice from some other group changes nothing
        n, msg = h._msg(OTHER_GROUP, STAFF, migrate_to_chat_id=-1007770001)
        await h._process({"update_id": n, "message": msg})
        assert h.bot.cfg.kitchen_chat_id == upgraded

        # customer hand-off goes to the new id, and staff there can still answer
        await h.say("/start")
        await h.press("Talk to us")
        await h.say("Are you open late?")
        relayed = h.last(upgraded)
        assert "open late" in relayed.text
        await h.say("Until 11", user=STAFF, chat_id=upgraded, reply_to=relayed.message_id)
        assert "Until 11" in h.last().text


async def test_send_follows_a_moved_staff_group(tmp_path):
    from telegram.error import ChatMigrated
    async with Harness(tmp_path, kitchen_chat_id=GROUP, support_chat_id=GROUP) as h:
        real = h.app.bot.send_message
        calls = []

        async def moved(chat_id, *a, **kw):
            calls.append(chat_id)
            if chat_id == GROUP:
                raise ChatMigrated(OTHER_GROUP)
            return await real(chat_id, *a, **kw)

        bot = type("Bot", (), {"send_message": staticmethod(moved)})()
        ctx = type("Ctx", (), {"bot": bot})()
        assert await h.bot.send(ctx, GROUP, "New order") is not None
        assert calls == [GROUP, OTHER_GROUP]
        assert h.bot.cfg.kitchen_chat_id == OTHER_GROUP
        assert h.bot.store.get_setting(STAFF_GROUP_KEY) == str(OTHER_GROUP)
