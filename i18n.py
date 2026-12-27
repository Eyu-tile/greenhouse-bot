"""Messages the bot sends customers about their order, in English, Amharic and Afaan Oromo.

The language comes from the customer's Telegram app (language_code) or the switch in the Mini App.
The Amharic and Afaan Oromo text was machine-written: have a native speaker read it before launch.
The ordering chat's menus and buttons are still English; errors, confirmations and payment steps are
translated. The Mini App has all three languages. Other modules may add keys in i18n_extra.T_EXTRA.
"""
from __future__ import annotations

import logging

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
    "pay_checked": {
        "en": "✅ We got your payment for <b>{code}</b>. The restaurant confirms your order in a moment.",
        "am": "✅ ለትዕዛዝ <b>{code}</b> ክፍያዎ ደርሶናል። ምግብ ቤቱ ትዕዛዝዎን በቅርቡ ያረጋግጣል።",
        "om": "✅ Kaffaltiin ajaja <b>{code}</b> nu ga'eera. Mana nyaataa ajaja keessan yeroo muraasa keessatti ni mirkaneessa.",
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
    "your_rider": {"en": "Your rider", "am": "አድራሽዎ", "om": "Geejjibaan keessan"},
    "rider_took": {
        "en": "🛵 <b>{who}</b> is bringing your order <b>{code}</b>.{call}",
        "am": "🛵 <b>{who}</b> ትዕዛዝዎን <b>{code}</b> እያመጣ ነው።{call}",
        "om": "🛵 <b>{who}</b> ajaja keessan <b>{code}</b> isiniif fidaa jira.{call}",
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
    "reject_reason": {
        "en": "\n\n📝 <b>Reason:</b> {reason}",
        "am": "\n\n📝 <b>ምክንያት፦</b> {reason}",
        "om": "\n\n📝 <b>Sababa:</b> {reason}",
    },
    "rr_pay_none": {
        "en": "We couldn't find your payment.",
        "am": "ክፍያዎን ማግኘት አልቻልንም።",
        "om": "Kaffaltii keessan argachuu hin dandeenye.",
    },
    "rr_pay_amount": {
        "en": "The amount paid doesn't match the order total.",
        "am": "የተከፈለው መጠን ከትዕዛዙ ድምር ጋር አይመሳሰልም።",
        "om": "Maallaqni kaffalame waliigala ajajaa wajjin wal hin simu.",
    },
    "rr_receipt_bad": {
        "en": "The receipt isn't clear or isn't a payment receipt.",
        "am": "ደረሰኙ ግልጽ አይደለም ወይም የክፍያ ደረሰኝ አይደለም።",
        "om": "Nagaheen ifa miti ykn nagahee kaffaltii miti.",
    },
    "rr_sold_out": {
        "en": "Something in your order is sold out.",
        "am": "በትዕዛዝዎ ውስጥ ያለ ምግብ አልቋል።",
        "om": "Wanti ajaja keessan keessa jiru dhumeera.",
    },
    "rr_too_far": {
        "en": "We can't deliver to your area right now.",
        "am": "አሁን ወደ አካባቢዎ ማድረስ አንችልም።",
        "om": "Amma naannoo keessanitti geessuu hin dandeenyu.",
    },
    "rr_busy": {
        "en": "We're too busy to take new orders right now.",
        "am": "አሁን በጣም ስራ ስለበዛብን አዲስ ትዕዛዝ መቀበል አንችልም።",
        "om": "Amma hojiin nu baay'ateera, ajaja haaraa fudhachuu hin dandeenyu.",
    },
    "rr_closing": {
        "en": "We're closing soon.",
        "am": "በቅርቡ እንዘጋለን።",
        "om": "Yeroo dhiyootti cufna.",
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

    # ---- order confirmations (screens.confirmed) ----
    "conf_transfer": {
        "en": "🧾 Receipt received! Order <b>{code}</b> is with our team.\nWe'll confirm as soon as the payment is "
              "checked.",
        "am": "🧾 ደረሰኙ ደርሷል! ትዕዛዝ <b>{code}</b> ቡድናችን ጋር ነው።\nክፍያው እንደተረጋገጠ እናሳውቅዎታለን።",
        "om": "🧾 Nagahee argameera! Ajajni <b>{code}</b> garee keenya bira jira.\nAkkuma kaffaltiin mirkanaa'een "
              "isin beeksifna.",
    },
    "conf_paid": {
        "en": "✅ {total} received. Order <b>{code}</b> confirmed!",
        "am": "✅ {total} ደርሷል። ትዕዛዝ <b>{code}</b> ተረጋግጧል!",
        "om": "✅ {total} argameera. Ajajni <b>{code}</b> mirkanaa'eera!",
    },
    "conf_cash_delivery": {
        "en": "✅ Order <b>{code}</b> placed! Please pay {total} on delivery.",
        "am": "✅ ትዕዛዝ <b>{code}</b> ተቀብለናል! እባክዎ ሲደርስልዎ {total} ይክፈሉ።",
        "om": "✅ Ajajni <b>{code}</b> galmaa'eera! Maaloo yeroo isin ga'u {total} kaffalaa.",
    },
    "conf_cash_pickup": {
        "en": "✅ Order <b>{code}</b> placed! Please pay {total} at pickup.",
        "am": "✅ ትዕዛዝ <b>{code}</b> ተቀብለናል! እባክዎ ሲወስዱ {total} ይክፈሉ።",
        "om": "✅ Ajajni <b>{code}</b> galmaa'eera! Maaloo yeroo fudhattan {total} kaffalaa.",
    },
    "conf_for": {"en": "\n🗓 For <b>{when}</b>", "am": "\n🗓 ለ<b>{when}</b>", "om": "\n🗓 <b>{when}</b>f"},
    # the bill: every line of what the customer pays
    "pack_box": {"en": "Pizza box", "am": "የፒዛ ሳጥን", "om": "Saanduqa piizaa"},
    "pack_foil": {"en": "Foil", "am": "ፎይል", "om": "Foyilii"},
    "bill_h": {"en": "🧾 <b>Your bill</b>", "am": "🧾 <b>የእርስዎ ሂሳብ</b>", "om": "🧾 <b>Herrega keessan</b>"},
    "bill_delivery": {"en": "Delivery", "am": "ማድረሻ", "om": "Geejjiba"},
    "bill_free": {"en": "Free", "am": "ነጻ", "om": "bilisa"},
    "bill_discount": {"en": "Discount", "am": "ቅናሽ", "om": "Hir'isa"},
    "bill_total": {"en": "Total", "am": "ጠቅላላ", "om": "Waliigala"},
    "conf_sending": {
        "en": "\n⏳ Sending it to the team…",
        "am": "\n⏳ ለቡድኑ እየላክን ነው…",
        "om": "\n⏳ Gareef erguu irra jirra…",
    },

    # ---- ratings (screens.rating_request / rating_thanks) ----
    "rate_meal": {
        "en": "Hope you enjoyed it! 😋 How was your <b>{dish}</b> from <b>{name}</b>?\nTap the stars for order {code}:",
        "am": "እንደወደዱት ተስፋ እናደርጋለን! 😋 ከ<b>{name}</b> ያዘዙት <b>{dish}</b> እንዴት ነበር?\nለትዕዛዝ {code} ኮከቦቹን ይንኩ:",
        "om": "Akka isin gammachiise abdanna! 😋 <b>{dish}</b> <b>{name}</b> irraa akkam ture?\nAjaja {code}f urjii tuqaa:",
    },
    "offer_open": {"en": "🍔 Open the app", "am": "🍔 መተግበሪያውን ይክፈቱ", "om": "🍔 Appii banaa"},
    "offer_stop": {"en": "🔕 No more offers", "am": "🔕 ቅናሾች አይላኩልኝ", "om": "🔕 Beeksisa hin ergininaa"},
    "offer_resume": {"en": "🔔 Send me offers again", "am": "🔔 ቅናሾችን እንደገና ይላኩልኝ", "om": "🔔 Beeksisa irra deebi'aa naa ergaa"},
    "offer_stopped": {"en": "Done: no more offer messages. You can still order any time.",
                      "am": "እሺ፣ ከእንግዲህ የቅናሽ መልእክት አይላክልዎትም። በማንኛውም ጊዜ ማዘዝ ይችላሉ።",
                      "om": "Tole: ergaan beeksisaa siif hin ergamu. Yeroo kamiyyuu ajajuu ni dandeessa."},
    "offer_resumed": {"en": "You'll get our offers again 🎉", "am": "ቅናሾቻችን እንደገና ይደርሱዎታል 🎉",
                      "om": "Beeksisni keenya irra deebi'ee si ga'a 🎉"},
    "offer_code": {"en": "🎟 Use code <code>{code}</code> for {offer} off", "am": "🎟 ኮድ <code>{code}</code> ይጠቀሙ፣ {offer} ቅናሽ",
                   "om": "🎟 Koodii <code>{code}</code> fayyadamaa, {offer} hir'ina"},
    "offer_until": {"en": "Until {d}", "am": "እስከ {d}", "om": "Hanga {d}"},
    "daily_pick": {"en": "🍽 <b>Today's pick: {name}</b>\nFrom {price}",
                   "am": "🍽 <b>የዛሬ ምርጫ: {name}</b>\nከ{price} ጀምሮ",
                   "om": "🍽 <b>Filannoo har'aa: {name}</b>\n{price} irraa eegalee"},
    "daily_title": {"en": "🍔 <b>Fresh today at GREEN HOUSE</b>", "am": "🍔 <b>ዛሬ ትኩስ በGREEN HOUSE</b>",
                    "om": "🍔 <b>Har'a haaraa GREEN HOUSE irratti</b>"},
    "daily_line": {"en": "Made fresh today. Order in a tap and we'll bring it to you 🛵",
                   "am": "ዛሬ ትኩስ ተዘጋጅቷል። በአንድ ንክኪ ይዘዙ፣ እናደርስልዎታለን 🛵",
                   "om": "Har'a haaraa qophaa'e. Tuqaa tokkoon ajajaa, isiniif fidna 🛵"},
    "daily_order": {"en": "🛒 Order now", "am": "🛒 አሁን ይዘዙ", "om": "🛒 Amma ajajaa"},
    "write_feedback": {"en": "✍️ Tell us more", "am": "✍️ ተጨማሪ ይንገሩን", "om": "✍️ Dabalataan nutti himaa"},
    "rate_good": {
        "en": "{stars} Thank you! 💚\nIf you enjoyed it, share the love and follow us:",
        "am": "{stars} እናመሰግናለን! 💚\nከወደዱት ለሌሎች ያጋሩ፣ ይከተሉን:",
        "om": "{stars} Galatoomaa! 💚\nYoo isin gammachiise, nu hordofaa:",
    },
    "rate_bad": {
        "en": "{stars} Thank you for telling us 🙏 We're sorry it wasn't great.\nTell our team what went wrong and "
              "we'll make it right.",
        "am": "{stars} ስለነገሩን እናመሰግናለን 🙏 ጥሩ ስላልነበረ ይቅርታ።\nምን እንደተበላሸ ለቡድናችን ይንገሩ፣ እናስተካክላለን።",
        "om": "{stars} Nutti himuu keessaniif galatoomaa 🙏 Gaarii waan hin turreef dhiifama.\nMaal akka dogoggore "
              "gareen keenya haa beeku, ni sirreessina.",
    },
    "btn_review": {"en": "⭐ Leave a Google review", "am": "⭐ በGoogle ግምገማ ይጻፉ", "om": "⭐ Google irratti yaada barreessaa"},
    "btn_talk": {"en": "💬 Talk to our team", "am": "💬 ቡድናችንን ያናግሩ", "om": "💬 Garee keenya haasofsiisaa"},

    # ---- bank / telebirr transfer (screens.transfer_instructions) ----
    "transfer": {
        "en": "📱 <b>Pay with {name}</b>\n\nSend <b>{total}</b> to:\n<code>{account}</code>{holder}\n\n"
              "Then send a <b>screenshot of the receipt</b> here 📸\nWe'll check it and start cooking right away.\n\n"
              "🔒 Pay only to this account. GREEN HOUSE never asks you to pay to another number by call or message.",
        "am": "📱 <b>በ{name} ይክፈሉ</b>\n\n<b>{total}</b> ወደዚህ ይላኩ:\n<code>{account}</code>{holder}\n\n"
              "ከዚያ የደረሰኙን <b>ስክሪንሾት</b> እዚህ ይላኩ 📸\nአረጋግጠን ወዲያው ማብሰል እንጀምራለን።\n\n"
              "🔒 ወደዚህ ሂሳብ ብቻ ይክፈሉ። GREEN HOUSE በስልክ ወይም በመልዕክት ወደ ሌላ ቁጥር እንዲከፍሉ በፍጹም አይጠይቅም።",
        "om": "📱 <b>{name}n kaffalaa</b>\n\n<b>{total}</b> gara kanaatti ergaa:\n<code>{account}</code>{holder}\n\n"
              "Sana booda <b>suuraa nagahee</b> asitti ergaa 📸\nMirkaneessinee battalumatti bilcheessuu jalqabna.\n\n"
              "🔒 Herrega kana qofatti kaffalaa. GREEN HOUSE bilbilaan yookaan ergaan lakkoofsa biraatti akka kaffaltan gonkumaa isin hin gaafatu.",
    },
    "btn_other_pay": {"en": "← Other payment options", "am": "← ሌላ የክፍያ መንገድ", "om": "← Karaa kaffaltii biraa"},

    # ---- errors and notices for customers (bot.py) ----
    "cart_empty": {
        "en": "Your cart is empty, or those dishes are no longer on the menu.",
        "am": "ጋሪዎ ባዶ ነው፣ ወይም እነዚያ ምግቦች ከምናሌው ወጥተዋል።",
        "om": "Gaariin keessan duwwaa dha, yookaan nyaanni sun tarree nyaataa irra hin jiru.",
    },
    "too_many": {
        "en": "That's a very big order 🙂 For more than {n} of one dish, please call us at {phone}.",
        "am": "ይህ በጣም ትልቅ ትዕዛዝ ነው 🙂 ከአንድ ምግብ ከ{n} በላይ ለማዘዝ በ{phone} ይደውሉልን።",
        "om": "Kun ajaja guddaa dha 🙂 Nyaata tokko {n} ol ajajuuf {phone} irratti nu bilbilaa.",
    },
    "order_later": {
        "en": " You can order for later instead.",
        "am": " በምትኩ ለሌላ ጊዜ ማዘዝ ይችላሉ።",
        "om": " Qooda isaa yeroo booda ajajuu dandeessu.",
    },
    "closed_cart_saved": {
        "en": "\nYour cart is saved.",
        "am": "\nጋሪዎ ተቀምጧል።",
        "om": "\nGaariin keessan kuufameera.",
    },
    "closed_app_later": {
        "en": " (In the app you can also order for later.)",
        "am": " (በመተግበሪያው ለሌላ ጊዜም ማዘዝ ይችላሉ።)",
        "om": " (Appii keessatti yeroo boodaafis ajajuu dandeessu.)",
    },
    "sold_out_app": {
        "en": "Sorry, sold out today: {items}. Please remove it from your cart.",
        "am": "ይቅርታ፣ ዛሬ አልቋል: {items}። እባክዎ ከጋሪዎ ያስወግዱት።",
        "om": "Dhiifama, har'a dhumeera: {items}. Maaloo gaarii keessan keessaa baasaa.",
    },
    "sold_out_one": {
        "en": "Sorry, that one is sold out today 😔",
        "am": "ይቅርታ፣ ያ ዛሬ አልቋል 😔",
        "om": "Dhiifama, inni sun har'a dhumeera 😔",
    },
    "sold_out_removed": {
        "en": "😔 Sold out today, so I took it out of your cart: {items}",
        "am": "😔 ዛሬ ስላለቀ ከጋሪዎ አውጥቼዋለሁ: {items}",
        "om": "😔 Har'a waan dhumeef gaarii keessan keessaa baaseera: {items}",
    },
    "menu_removed": {
        "en": "ℹ️ No longer on the menu, so I took it out of your cart: {items}",
        "am": "ℹ️ ከምናሌው ስለወጣ ከጋሪዎ አውጥቼዋለሁ: {items}",
        "om": "ℹ️ Tarree nyaataa irra waan hin jirreef gaarii keessan keessaa baaseera: {items}",
    },
    "a_dish": {"en": "a dish", "am": "አንድ ምግብ", "om": "nyaata tokko"},
    "choose_fulfillment": {
        "en": "Please choose delivery or pickup.",
        "am": "እባክዎ ማድረስ ወይም መውሰድ ይምረጡ።",
        "om": "Maaloo geejjiba yookaan fudhachuu filadhaa.",
    },
    "need_address": {
        "en": "Please tell us where to deliver, or pin it on the map.",
        "am": "እባክዎ የት እንደምናደርስ ይንገሩን ወይም በካርታው ላይ ምልክት ያድርጉ።",
        "om": "Maaloo eessatti akka geessinu nutti himaa, yookaan kaartaa irratti mallattoo godhaa.",
    },
    "need_pin": {
        "en": "Please pin your location on the map, so we can check we deliver there.",
        "am": "እባክዎ እዚያ ማድረስ እንደምንችል እንድናረጋግጥ ቦታዎን በካርታው ላይ ምልክት ያድርጉ።",
        "om": "Maaloo bakka keessan kaartaa irratti mallattoo godhaa, akka achitti geessuu dandeenyu "
              "mirkaneessinuuf.",
    },
    "share_location": {
        "en": "📍 Please also share your location (📎 → Location), so we can check we deliver there.",
        "am": "📍 እባክዎ ቦታዎንም ያጋሩ (📎 → Location)፣ እዚያ ማድረስ እንደምንችል እንድናረጋግጥ።",
        "om": "📍 Maaloo bakka keessanis qoodaa (📎 → Location), akka achitti geessuu dandeenyu mirkaneessinuuf.",
    },
    "zone_error": {
        "en": "📍 {error} Please send another address, or choose pickup.",
        "am": "📍 {error} እባክዎ ሌላ አድራሻ ይላኩ ወይም መውሰድ ይምረጡ።",
        "om": "📍 {error} Maaloo teessoo biraa ergaa, yookaan fudhachuu filadhaa.",
    },
    "need_rider_phone": {
        "en": "Please add a phone number the rider can call.",
        "am": "እባክዎ አድራሹ የሚደውልበት ስልክ ቁጥር ያስገቡ።",
        "om": "Maaloo lakkoofsa bilbilaa geejjibaan bilbiluu danda'u galchaa.",
    },
    "price_changed": {
        "en": "The price changed to {total}. Please check your order and try again.",
        "am": "ዋጋው ወደ {total} ተቀይሯል። እባክዎ ትዕዛዝዎን አይተው እንደገና ይሞክሩ።",
        "om": "Gatiin gara {total}tti jijjiirameera. Maaloo ajaja keessan ilaalaa irra deebi'aa yaalaa.",
    },
    "check_order": {
        "en": "Please check your order and try again.",
        "am": "እባክዎ ትዕዛዝዎን አይተው እንደገና ይሞክሩ።",
        "om": "Maaloo ajaja keessan ilaalaa irra deebi'aa yaalaa.",
    },
    "card_no_promo": {
        "en": "Card payment can't be used with a promo code or a later time yet. Please choose another way to pay.",
        "am": "በካርድ መክፈል ከፕሮሞ ኮድ ወይም ከሌላ ጊዜ ትዕዛዝ ጋር ገና አይሰራም። እባክዎ ሌላ የክፍያ መንገድ ይምረጡ።",
        "om": "Kaardiin kaffaluun koodii promoo yookaan ajaja yeroo boodaa wajjin ammaaf hin hojjetu. Maaloo karaa "
              "biraa filadhaa.",
    },
    "choose_payment": {
        "en": "Please choose how you'd like to pay.",
        "am": "እባክዎ እንዴት መክፈል እንደሚፈልጉ ይምረጡ።",
        "om": "Maaloo akkamitti kaffaluu akka barbaaddan filadhaa.",
    },
    "chapa_failed": {
        "en": "Online payment couldn't start right now. Please try again, or choose another way to pay.",
        "am": "የኦንላይን ክፍያ አሁን መጀመር አልቻለም። እባክዎ እንደገና ይሞክሩ ወይም ሌላ የክፍያ መንገድ ይምረጡ።",
        "om": "Kaffaltiin online amma jalqabuu hin dandeenye. Maaloo irra deebi'aa yaalaa, yookaan karaa biraa "
              "filadhaa.",
    },
    "already_placed": {
        "en": "This order was already placed or changed 🙂",
        "am": "ይህ ትዕዛዝ ቀድሞ ተልኳል ወይም ተቀይሯል 🙂",
        "om": "Ajajni kun duraan ergameera yookaan jijjiirameera 🙂",
    },
    "invoice_changed": {
        "en": "Your order changed since this invoice was created. Please review it and tap Pay again.",
        "am": "ይህ ደረሰኝ ከተዘጋጀ በኋላ ትዕዛዝዎ ተቀይሯል። እባክዎ አይተው እንደገና ክፈል ይንኩ።",
        "om": "Erga nagaheen kun qophaa'ee ajajni keessan jijjiirameera. Maaloo ilaalaa irra deebi'aa kaffali tuqaa.",
    },
    "payment_no_order": {
        "en": "✅ Payment received. Our team will confirm your order shortly.",
        "am": "✅ ክፍያው ደርሷል። ቡድናችን ትዕዛዝዎን በቅርቡ ያረጋግጣል።",
        "om": "✅ Kaffaltiin argameera. Gareen keenya ajaja keessan dhiyootti ni mirkaneessa.",
    },
    "receipt_expired": {
        "en": "⌛ That payment step expired. Please place your order again.",
        "am": "⌛ ያ የክፍያ ደረጃ ጊዜው አልፏል። እባክዎ እንደገና ያዝዙ።",
        "om": "⌛ Sadarkaan kaffaltii sun yeroon isaa darbeera. Maaloo irra deebi'aa ajajaa.",
    },
    "receipt_refused": {
        "en": "{reason}\nIf you already sent the money, please call us at {phone} and we'll refund it.",
        "am": "{reason}\nገንዘቡን አስቀድመው ልከው ከሆነ በ{phone} ይደውሉልን፣ እንመልስልዎታለን።",
        "om": "{reason}\nYoo maallaqa duraan ergitan, {phone} irratti nu bilbilaa, ni deebisna.",
    },
    "send_receipt": {
        "en": "Please send a <b>screenshot</b> of the payment receipt 📸, or tap “Other payment options”.",
        "am": "እባክዎ የክፍያ ደረሰኙን <b>ስክሪንሾት</b> ይላኩ 📸፣ ወይም “ሌላ የክፍያ መንገድ” ይንኩ።",
        "om": "Maaloo <b>suuraa</b> nagahee kaffaltii ergaa 📸, yookaan “Karaa kaffaltii biraa” tuqaa.",
    },
    "paid_back": {
        "en": "🙏 Thanks! We're checking your payment; you'll get the confirmation here in a moment.",
        "am": "🙏 እናመሰግናለን! ክፍያዎን እያረጋገጥን ነው፤ ማረጋገጫው በቅርቡ እዚህ ይደርስዎታል።",
        "om": "🙏 Galatoomaa! Kaffaltii keessan mirkaneessaa jirra; mirkaneessi yeroo gabaabaatti asitti isin ga'a.",
    },
    "phone_saved": {
        "en": "Thanks! 📱 {phone} saved.",
        "am": "እናመሰግናለን! 📱 {phone} ተቀምጧል።",
        "om": "Galatoomaa! 📱 {phone} kuufameera.",
    },
    "location_later": {
        "en": "Thanks! I'll use that when you check out 📍",
        "am": "እናመሰግናለን! ሲያዝዙ እጠቀምበታለሁ 📍",
        "om": "Galatoomaa! Yeroo ajajjan itti fayyadama 📍",
    },
    "only_text": {
        "en": "I can read text messages 🙂 Tap a button or tell me what you'd like.",
        "am": "የጽሑፍ መልእክት ማንበብ እችላለሁ 🙂 ቁልፍ ይንኩ ወይም ምን እንደሚፈልጉ ይንገሩኝ።",
        "om": "Ergaa barreeffamaa dubbisuu nan danda'a 🙂 Qabduu tuqaa yookaan maal akka barbaaddan natti himaa.",
    },
    "not_understood": {
        "en": "Sorry, I didn't quite get that 🙈 Tap a button below, or tell me what you'd like to eat.",
        "am": "ይቅርታ፣ በደንብ አልገባኝም 🙈 ከታች ያለውን ቁልፍ ይንኩ ወይም ምን መብላት እንደሚፈልጉ ይንገሩኝ።",
        "om": "Dhiifama, sirriitti hin hubanne 🙈 Qabduu armaan gadii tuqaa, yookaan maal nyaachuu akka barbaaddan "
              "natti himaa.",
    },
    "kitchen_unreachable": {
        "en": "⚠️ We couldn't reach the kitchen automatically. Please call us at {phone}.",
        "am": "⚠️ ወጥ ቤቱን በራስ-ሰር ማግኘት አልቻልንም። እባክዎ በ{phone} ይደውሉልን።",
        "om": "⚠️ Kushinaa ofumaan qunnamuu hin dandeenye. Maaloo {phone} irratti nu bilbilaa.",
    },
    "oops": {
        "en": "Oops, something went wrong on our side. Please try again.",
        "am": "ይቅርታ፣ በእኛ በኩል ችግር ተፈጥሯል። እባክዎ እንደገና ይሞክሩ።",
        "om": "Dhiifama, gama keenyaan rakkoon uumameera. Maaloo irra deebi'aa yaalaa.",
    },
}


def lang_of(code: str | None) -> str:
    code = (code or "").lower()[:2]
    return code if code in LANGS else "en"


def _extra() -> dict:
    """Keys other modules add (i18n_extra.T_EXTRA = {"en": {key: text}, "am": {...}, "om": {...}})."""
    try:
        from i18n_extra import T_EXTRA
    except ImportError:
        return {}
    return T_EXTRA if isinstance(T_EXTRA, dict) else {}


def tr(lang: str, key: str, **kw) -> str:
    lang = lang_of(lang)
    if key in T:
        text = T[key].get(lang) or T[key]["en"]
    else:
        extra = _extra()
        text = (extra.get(lang) or {}).get(key) or (extra.get("en") or {}).get(key)
        if text is None:  # a missing text must not break an order: show the key and log it
            logging.getLogger(__name__).warning("i18n: no text for %r", key)
            return key
    return text.format(**kw) if kw else text
