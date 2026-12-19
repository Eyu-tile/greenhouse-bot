"""One-time Telegram profile setup for the GREEN HOUSE bot.

Sets the bot's display name, the "What can this bot do?" description, the short profile text and the
command menu, using TELEGRAM_BOT_TOKEN from .env. Then checks the staff group.

    python setup_telegram.py

Safe to run again whenever you change restaurant.json.
"""
from __future__ import annotations

import asyncio

from telegram import Bot, BotCommand
from telegram.error import TelegramError

from config import load_config
from menu import load_restaurant

COMMANDS = [
    BotCommand("start", "Home"),
    BotCommand("menu", "See the menu"),
    BotCommand("cart", "Your cart"),
    BotCommand("track", "Track your order"),
    BotCommand("team", "Talk to a person"),
    BotCommand("help", "Address, phones & info"),
    BotCommand("share", "Share the menu with a friend"),
    BotCommand("rider", "Deliver for GREEN HOUSE"),
]


async def main() -> None:
    cfg = load_config()
    if not cfg.bot_token:
        raise SystemExit("Put TELEGRAM_BOT_TOKEN in .env first (from @BotFather).")
    r = load_restaurant(cfg.restaurant_path)
    phones = " · ".join(r.phones[:2])
    description = (
        f"🍔 {r.name} · {r.tagline}\n"
        f"Pizza, burgers, fresh juice & shakes in {r.address}.\n\n"
        "• Order from the full menu with photos\n"
        f"• {r.delivery_note or 'Delivery or pickup'}\n"
        "• Pay cash, telebirr or CBE\n"
        "• Live order tracking\n\n"
        f"📞 {phones}\nTap START to order 👇"
    )
    about = f"{r.tagline} 🍔🧃 Order online · {r.delivery_note} · 📞 {r.phone}"

    async with Bot(cfg.bot_token) as bot:
        me = await bot.get_me()
        print(f"Connected to @{me.username}")
        await bot.set_my_name(r.name)
        await bot.set_my_description(description[:512])
        await bot.set_my_short_description(about[:120])
        await bot.set_my_commands(COMMANDS)
        print("✅ Name, description, about text and command menu set")

        for label, chat_id in (("Kitchen", cfg.kitchen_chat_id), ("Support", cfg.support_chat_id)):
            if not chat_id:
                print(f"⚠️  {label} chat not set: add the bot to your staff group and send /setgroup there "
                      "(or put the /chatid number in STAFF_CHAT_ID in .env)")
                continue
            try:
                chat = await bot.get_chat(chat_id)
                member = await bot.get_chat_member(chat_id, me.id)
                print(f"✅ {label} chat: {chat.title} (bot is {member.status})")
            except TelegramError as e:
                print(f"⚠️  {label} chat {chat_id}: {e}. Is the bot in that group?")

        if not me.can_read_all_group_messages:
            print("ℹ️  Privacy mode is on: staff must REPLY to the bot's messages to answer customers "
                  "(that's how it is designed, so this is fine).")
    print(f"\nDone. Open https://t.me/{me.username} and press Start.")


if __name__ == "__main__":
    asyncio.run(main())
