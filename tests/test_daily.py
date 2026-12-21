"""The daily message: a reminder to customers at a set time, with today's dish."""
from __future__ import annotations

import asyncio
import calendar
import time

from tests.test_flow import CUSTOMER
from tests.test_staff import ADMIN, OWNER, RIDER, Api, setup_team, team_harness

OTHER = {"id": 1002, "is_bot": False, "first_name": "Hana"}


def at(day: str, hhmm: str) -> float:
    """A moment in the shop's time (UTC+3) as a Unix time."""
    return calendar.timegm(time.strptime(f"{day} {hhmm}", "%Y-%m-%d %H:%M")) - 3 * 3600


async def finish(b) -> dict:
    for _ in range(200):
        task = getattr(b, "_daily_task", None)
        if task is None or task.done():
            break
        await asyncio.sleep(0.02)
    return b.daily_run


async def test_the_daily_message_goes_out_once_at_its_time(tmp_path):
    async with team_harness(tmp_path, webapp_url="https://gh.example/app") as h, Api(h) as api:
        await setup_team(h, api)
        for u in (CUSTOMER, OTHER):
            await h.send(user=u, text="/start")
        b = h.app.bot_data["restaurant_bot"]
        # only managers can see or change it
        assert (await api.post("/api/staff/daily", RIDER)).status_code == 403
        assert (await api.post("/api/staff/daily", CUSTOMER)).status_code == 403
        r = await api.ok("/api/staff/daily", ADMIN)
        assert r["daily"]["on"] is False and r["next"] is None and r["reach"] >= 2
        bad = await api.post("/api/staff/daily", ADMIN, save={"on": True, "time": "25:00"})
        assert bad.status_code == 400 and "11:30" in bad.json()["error"]
        bad = await api.post("/api/staff/daily", ADMIN, save={"on": True, "days": []})
        assert bad.status_code == 400 and "day" in bad.json()["error"]
        # Monday to Saturday at 11:30, a different dish each day
        r = await api.ok("/api/staff/daily", OWNER, save={"on": True, "time": "11:30", "days": [0, 1, 2, 3, 4, 5],
                                                          "dish": "auto", "text": ""})
        assert r["daily"]["on"] and r["next"] and r["today"]

        monday, sunday = "2026-12-21", "2026-12-27"
        await b.daily_tick(now=at(monday, "11:29"))          # too early
        assert not b.daily_run
        await b.daily_tick(now=at(sunday, "11:45"))          # not a sending day
        assert not b.daily_run
        await b.daily_tick(now=at(monday, "11:31"))
        run = await finish(b)
        assert run["date"] == monday and run["done"] and run["sent"] >= 2 and run["failed"] == 0
        msg = h.last(CUSTOMER["id"])
        assert msg.photo, "today's dish comes as a photo card"
        assert "Today's pick" in msg.text and run["dish_name"] in msg.text
        labels = [label for label, _ in msg.buttons()]
        assert any("Order now" in x for x in labels) and any("No more offers" in x for x in labels)
        # once a day: later ticks the same day send nothing more
        sent = run["sent"]
        await b.daily_tick(now=at(monday, "12:10"))
        assert (await finish(b))["sent"] == sent
        # the next day it's another dish
        tuesday_dish = b.daily_dish("2026-12-22")
        assert tuesday_dish is not None and tuesday_dish.name != run["dish_name"] or len(
            [i for c in b.menu.categories for i in c.items if b._has_card(i)]) == 1

        # a customer who turned offers off doesn't get it
        await h.press("No more offers")
        await b.daily_tick(now=at("2026-12-22", "11:40"))
        run = await finish(b)
        assert run["date"] == "2026-12-22" and run["sent"] == sent - 1


async def test_the_daily_message_waits_for_the_shop_and_steps_aside_for_an_offer(tmp_path):
    async with team_harness(tmp_path, webapp_url="https://gh.example/app") as h, Api(h) as api:
        await setup_team(h, api)
        await h.send(user=CUSTOMER, text="/start")
        b = h.app.bot_data["restaurant_bot"]
        await api.ok("/api/staff/daily", OWNER, save={"on": True, "time": "09:00", "dish": "", "text": "Fresh <injera> today"})
        day = "2026-12-21"
        # shop opens at 10:00: nothing at 09:30, then it goes out as soon as it opens (inside the 2 hours)
        await api.ok("/api/staff/rules", OWNER, rules={"hours": {"enabled": True, "open": "10:00", "close": "22:00"}})
        await b.daily_tick(now=at(day, "09:30"))
        assert not b.daily_run
        await b.daily_tick(now=at(day, "10:01"))
        run = await finish(b)
        assert run["sent"] >= 1 and run["dish_name"] == ""
        msg = h.last(CUSTOMER["id"])
        assert not msg.photo and "Fresh &lt;injera&gt; today" in msg.text   # their words, safely shown
        # too late in the day (past the 2 hours) it doesn't go out at all
        await b.daily_tick(now=at("2026-12-22", "11:30"))
        assert b.daily_run["date"] == day
        # an offer message went out this morning: the daily one skips today
        b._save_json("broadcast", {"at": at("2026-12-23", "08:00"), "done": True})
        await b.daily_tick(now=at("2026-12-23", "10:05"))
        assert b.daily_run == {**b.daily_run, "date": "2026-12-23", "skipped": "offer"}
        # turned off: nothing
        await api.ok("/api/staff/daily", OWNER, save={"on": False})
        await b.daily_tick(now=at("2026-12-24", "10:05"))
        assert b.daily_run["date"] == "2026-12-23"


async def test_a_test_send_goes_only_to_the_manager(tmp_path):
    async with team_harness(tmp_path, webapp_url="https://gh.example/app") as h, Api(h) as api:
        await setup_team(h, api)
        await h.send(user=CUSTOMER, text="/start")
        await h.send(user=ADMIN, text="/start")
        b = h.app.bot_data["restaurant_bot"]
        before = h.last(CUSTOMER["id"])
        r = await api.ok("/api/staff/daily", ADMIN, test=True, draft={"text": "Try our new wrap", "dish": "auto"})
        assert r["daily"]["text"] == ""                       # the test didn't save anything
        msg = h.last(ADMIN["id"])
        assert "Try our new wrap" in msg.text and msg.photo
        assert h.last(CUSTOMER["id"]) is before or h.last(CUSTOMER["id"]).text == before.text
        assert not b.daily_run


async def test_a_restart_carries_on_where_it_stopped(tmp_path):
    async with team_harness(tmp_path, webapp_url="https://gh.example/app") as h, Api(h) as api:
        await setup_team(h, api)
        for u in (CUSTOMER, OTHER):
            await h.send(user=u, text="/start")
        b = h.app.bot_data["restaurant_bot"]
        await api.ok("/api/staff/daily", OWNER, save={"on": True, "time": "11:30", "dish": ""})
        day = "2026-12-21"
        first = sorted(u for u, _, _ in b.store.offer_chats())[0]
        # as if the server stopped after the first customer
        b._save_json("daily_run", {"date": day, "at": at(day, "11:30"), "touched": at(day, "11:31"), "total": 9,
                                   "sent": 1, "failed": 0, "after": first, "done": False, "dish": "", "dish_name": ""})
        await b.daily_tick(now=at(day, "11:40"))
        run = await finish(b)
        assert run["done"] and run["sent"] == len(b.store.offer_chats())
