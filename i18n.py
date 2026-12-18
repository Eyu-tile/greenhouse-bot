"""Messages the bot sends customers about their order, in English, Amharic and Afaan Oromo.

The language comes from the customer's Telegram app (language_code) or the switch in the Mini App.
The Amharic and Afaan Oromo text was machine-written: have a native speaker read it before launch.
The ordering chat itself (menus, buttons) is still English; the Mini App has all three languages.
"""
from __future__ import annotations

LANGS = ("en", "am", "om")

T = {
    "accepted": {
        "en": "{paid}👨‍🍳 The kitchen has your order <b>{code}</b>!\nReady in about <b>{eta} min</b>.",
        "am": "{paid}👨‍🍳 ትዕዛዝዎ <b>{code}</b> ወጥ ቤት ደርሷል!\nበ<b>{eta} ደቂቃ</b> ገደማ ይደርሳል።",
        "om": "{paid}👨‍🍳 Ajajni keessan <b>{code}</b> kushinaa ga'eera!\nDaqiiqaa <b>{eta}</b> keessatti qophaa'a.",
    },
    "accepted_later": {
        "en": "{paid}✅ Order <b>{code}</b> is confirmed for <b>{when}</b>.",
        "am": "{paid}✅ ትዕዛዝ <b>{code}</b> ለ<b>{when}</b> ተረጋግጧል።",
        "om": "{paid}✅ Ajajni <b>{code}</b> <b>{when}</b>f mirkanaa'eera.",
    },
    "paid_ok": {
        "en": "Payment confirmed ✅\n",
        "am": "ክፍያዎ ተረጋግጧል ✅\n",
        "om": "Kaffaltiin mirkanaa'eera ✅\n",
    },
    "ready_delivery": {
        "en": "🍔 Your order is ready! Handing it to the rider now.",
        "am": "🍔 ትዕዛዝዎ ዝግጁ ነው! አሁን ለአድራሹ እየሰጠን ነው።",
        "om": "🍔 Ajajni keessan qophaa'eera! Amma geejjibaaf kennaa jirra.",
    },
    "ready_pickup": {
        "en": "🍔 Your order <b>{code}</b> is ready! Come pick it up at {place}.",
        "am": "🍔 ትዕዛዝዎ <b>{code}</b> ዝግጁ ነው! {place} መጥተው ይውሰዱ።",
        "om": "🍔 Ajajni keessan <b>{code}</b> qophaa'eera! {place} dhufaa fudhadhaa.",
    },
    "out": {
        "en": "🛵 Your rider{who} is on the way!{call}",
        "am": "🛵 አድራሽዎ{who} በመንገድ ላይ ነው!{call}",
        "om": "🛵 Geejjibaan keessan{who} karaa irra jira!{call}",
    },
    "code": {
        "en": "\n🔐 Give the rider this code: <b>{code}</b>",
        "am": "\n🔐 ይህን ቁጥር ለአድራሹ ይስጡ: <b>{code}</b>",
        "om": "\n🔐 Lakkoofsa kana geejjibaaf kennaa: <b>{code}</b>",
    },
    "near": {
        "en": "🛵 Your rider is about <b>2 minutes away</b>. Please get ready!{code}",
        "am": "🛵 አድራሽዎ <b>2 ደቂቃ ገደማ</b> ቀርቷል። እባክዎ ይዘጋጁ!{code}",
        "om": "🛵 Geejjibaan keessan <b>daqiiqaa 2</b> qofa hafa. Qophaa'aa!{code}",
    },
    "delivered": {
        "en": "✅ Delivered. Enjoy your meal! 😋💚",
        "am": "✅ ደርሷል። መልካም ምግብ! 😋💚",
        "om": "✅ Ga'eera. Nyaata gaarii! 😋💚",
    },
    "picked_up": {
        "en": "✅ Picked up. Enjoy your meal! 😋💚",
        "am": "✅ ተወስዷል። መልካም ምግብ! 😋💚",
        "om": "✅ Fudhatameera. Nyaata gaarii! 😋💚",
    },
    "rejected": {
        "en": "😔 Sorry, we can't take order <b>{code}</b> right now.{refund} Please call us at {phone}.",
        "am": "😔 ይቅርታ፣ ትዕዛዝ <b>{code}</b> አሁን መቀበል አልቻልንም።{refund} እባክዎ በ{phone} ይደውሉልን።",
        "om": "😔 Dhiifama, ajaja <b>{code}</b> amma fudhachuu hin dandeenye.{refund} Maaloo {phone} irratti nu bilbilaa.",
    },
    "refund": {
        "en": " Your payment will be refunded.",
        "am": " ክፍያዎ ይመለስልዎታል።",
        "om": " Kaffaltiin keessan isiniif deebi'a.",
    },
    "cancelled": {
        "en": "❌ Order <b>{code}</b> is cancelled.{refund}",
        "am": "❌ ትዕዛዝ <b>{code}</b> ተሰርዟል።{refund}",
        "om": "❌ Ajajni <b>{code}</b> haqameera.{refund}",
    },
    "waiting": {
        "en": "⏳ Sorry for the wait! Our team is checking order <b>{code}</b>. "
              "If you're in a hurry, call us at {phone}.",
        "am": "⏳ ስለቆየ ይቅርታ! ቡድናችን ትዕዛዝ <b>{code}</b>ን እያየ ነው። ቸኩለው ከሆነ በ{phone} ይደውሉ።",
        "om": "⏳ Turtii kanaaf dhiifama! Gareen keenya ajaja <b>{code}</b> ilaalaa jira. "
              "Yoo ariifattan {phone} irratti bilbilaa.",
    },
    "rate_rider": {
        "en": "And how was your rider, <b>{name}</b>? 🛵",
        "am": "አድራሽዎ <b>{name}</b> እንዴት ነበር? 🛵",
        "om": "Geejjibaan keessan <b>{name}</b> akkam ture? 🛵",
    },
    "thanks": {
        "en": "Thank you! 💚",
        "am": "እናመሰግናለን! 💚",
        "om": "Galatoomaa! 💚",
    },
    "track": {"en": "📦 Track order", "am": "📦 ትዕዛዜን ተከታተል", "om": "📦 Ajaja hordofi"},
}


def lang_of(code: str | None) -> str:
    code = (code or "").lower()[:2]
    return code if code in LANGS else "en"


def tr(lang: str, key: str, **kw) -> str:
    text = T[key].get(lang_of(lang)) or T[key]["en"]
    return text.format(**kw) if kw else text
