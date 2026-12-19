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
