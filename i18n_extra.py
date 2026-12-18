"""More customer-facing texts (shop rules, ordering errors, the Mini App API), in English, Amharic and
Afaan Oromo. Kept apart from i18n.py; `i18n.tr` also looks here.

The Amharic and Afaan Oromo text was machine-written: have a native speaker read it before launch.
"""
from __future__ import annotations

T_EXTRA = {
    "en": {
        "closed_until": "😴 We're closed right now. We open again {when}.",
        "closed_now": "😴 We're not taking orders right now. Please try again a bit later!",
        "blocked": "Sorry, we can't take orders from this account. Please call us at {phone}.",
        "too_many_open": "You already have {n} orders in progress. Please wait until one arrives, or call us.",
        "need_phone": "For your first cash order, please share your phone number from Telegram (one tap).",
        "sched_off": "Ordering for later is switched off.",
        "sched_pick": "Please choose a time.",
        "sched_min": "Please choose a time at least {n} minutes from now.",
        "sched_max": "You can order up to {n} days ahead.",
        "sched_closed": "We're closed at that time. Please choose another time.",
        "too_far": "Sorry, we deliver up to {max:g} km from the shop, and that spot is {km:.1f} km away.",
        "promo_invalid": "That promo code isn't valid.",
        "promo_min": "That code needs an order of at least {amount}.",
        "promo_mine": "You've already used that code.",
        "rate_later": "You can rate an order once it has arrived.",
        "place_unknown": "Unknown place.",
        "place_empty": "Add an address or pin the spot.",
        "order_not_found": "Order not found.",
        "cant_cancel": "The kitchen has already started on it, so it can't be cancelled here. "
                       "Please call us at {phone}.",
        "open_in_telegram": "Please open this from the GREEN HOUSE bot in Telegram.",
        "bad_request": "Something in that request wasn't right. Please try again.",
        "too_big": "That's too much data in one go.",
        "slow_down": "Too many taps in a row. Please wait a few seconds and try again.",
        "payment_not_found": "Payment not found.",
        "payment_cancelled": "OK, that online payment was cancelled. You can choose another way to pay.",
        "payment_new": "You started a new online payment, so this one was cancelled.",
        "overdue": "⏳ Sorry, order <b>{code}</b> is taking longer than we promised. It's on its way as fast "
                   "as we can. If you need us, call {phone}.",
    },
    "am": {
        "closed_until": "😴 አሁን ዝግ ነን። እንደገና የምንከፍተው {when} ነው።",
        "closed_now": "😴 አሁን ትዕዛዝ እየተቀበልን አይደለም። እባክዎ ትንሽ ቆይተው ይሞክሩ!",
        "blocked": "ይቅርታ፣ ከዚህ መለያ ትዕዛዝ መቀበል አንችልም። እባክዎ በ{phone} ይደውሉልን።",
        "too_many_open": "{n} ትዕዛዞች በሂደት ላይ አሉዎት። አንዱ እስኪደርስ ይጠብቁ ወይም ይደውሉልን።",
        "need_phone": "ለመጀመሪያ የጥሬ ገንዘብ ትዕዛዝዎ፣ እባክዎ ስልክ ቁጥርዎን ከቴሌግራም ያጋሩ (አንድ ንክኪ)።",
        "sched_off": "ለበኋላ ማዘዝ ተዘግቷል።",
        "sched_pick": "እባክዎ ሰዓት ይምረጡ።",
        "sched_min": "እባክዎ ከአሁን ቢያንስ {n} ደቂቃ በኋላ ያለ ሰዓት ይምረጡ።",
        "sched_max": "እስከ {n} ቀን አስቀድመው ማዘዝ ይችላሉ።",
        "sched_closed": "በዚያ ሰዓት ዝግ ነን። እባክዎ ሌላ ሰዓት ይምረጡ።",
        "too_far": "ይቅርታ፣ የምናደርሰው ከሱቁ እስከ {max:g} ኪ.ሜ ብቻ ነው፣ ያ ቦታ {km:.1f} ኪ.ሜ ይርቃል።",
        "promo_invalid": "ያ የቅናሽ ኮድ አይሰራም።",
        "promo_min": "ይህ ኮድ ቢያንስ {amount} የሆነ ትዕዛዝ ይፈልጋል።",
        "promo_mine": "ያንን ኮድ ቀድመው ተጠቅመውበታል።",
        "rate_later": "ትዕዛዙ ከደረሰ በኋላ ደረጃ መስጠት ይችላሉ።",
        "place_unknown": "ያልታወቀ ቦታ።",
        "place_empty": "አድራሻ ያስገቡ ወይም ቦታውን በካርታ ላይ ያመልክቱ።",
        "order_not_found": "ትዕዛዙ አልተገኘም።",
        "cant_cancel": "ወጥ ቤቱ ሥራ ጀምሯል፣ ስለዚህ እዚህ መሰረዝ አይቻልም። እባክዎ በ{phone} ይደውሉልን።",
        "open_in_telegram": "እባክዎ ይህን ከGREEN HOUSE ቦት በቴሌግራም ይክፈቱ።",
        "bad_request": "በጥያቄው ውስጥ የሆነ ነገር ትክክል አልነበረም። እባክዎ እንደገና ይሞክሩ።",
        "too_big": "በአንድ ጊዜ በጣም ብዙ መረጃ ነው።",
        "slow_down": "በጣም ብዙ ጊዜ ተጫኑ። እባክዎ ጥቂት ሰከንዶች ቆይተው ይሞክሩ።",
        "payment_not_found": "ክፍያው አልተገኘም።",
        "payment_cancelled": "እሺ፣ ያ የኦንላይን ክፍያ ተሰርዟል። ሌላ የመክፈያ መንገድ መምረጥ ይችላሉ።",
        "payment_new": "አዲስ የኦንላይን ክፍያ ስለጀመሩ ይህኛው ተሰርዟል።",
        "overdue": "⏳ ይቅርታ፣ ትዕዛዝ <b>{code}</b> ቃል ከገባነው በላይ እየዘገየ ነው። በተቻለ ፍጥነት እያደረስን ነው። "
                   "ከፈለጉን በ{phone} ይደውሉ።",
    },
    "om": {
        "closed_until": "😴 Amma cufneerra. Yeroo itti aanu {when} banna.",
        "closed_now": "😴 Amma ajaja hin fudhannu. Maaloo xiqqoo booda yaalaa!",
        "blocked": "Dhiifama, herrega kana irraa ajaja fudhachuu hin dandeenyu. Maaloo {phone} irratti nu bilbilaa.",
        "too_many_open": "Ajajni {n} adeemsa irra jiru qabdu. Hanga tokko ga'utti eegaa, yookaan nu bilbilaa.",
        "need_phone": "Ajaja maallaqa callaa jalqabaaf, maaloo lakkoofsa bilbilaa keessan Telegram irraa qoodaa.",
        "sched_off": "Booda ajajuun cufameera.",
        "sched_pick": "Maaloo yeroo filadhaa.",
        "sched_min": "Maaloo yeroo amma irraa yoo xiqqaate daqiiqaa {n} booda jiru filadhaa.",
        "sched_max": "Hanga guyyaa {n} dursitanii ajajuu dandeessu.",
        "sched_closed": "Yeroo sanatti cufneerra. Maaloo yeroo biraa filadhaa.",
        "too_far": "Dhiifama, suuqii irraa hanga km {max:g} qofa geessina; bakki sun km {km:.1f} fagaata.",
        "promo_invalid": "Koodiin hir'isaa sun hin hojjetu.",
        "promo_min": "Koodiin kun ajaja yoo xiqqaate {amount} barbaada.",
        "promo_mine": "Koodii sana duraan itti fayyadamtaniittu.",
        "rate_later": "Ajajni erga ga'ee booda sadarkaa kennuu dandeessu.",
        "place_unknown": "Bakka hin beekamne.",
        "place_empty": "Teessoo galchaa yookaan bakka sana kaartaa irratti mallattoo godhaa.",
        "order_not_found": "Ajajni hin argamne.",
        "cant_cancel": "Kushinaan hojii jalqabeera, kanaaf asitti haquun hin danda'amu. "
                       "Maaloo {phone} irratti nu bilbilaa.",
        "open_in_telegram": "Maaloo kana bot GREEN HOUSE Telegram keessaa banaa.",
        "bad_request": "Gaaffii sana keessa wanti tokko sirrii hin turre. Maaloo irra deebi'aa yaalaa.",
        "too_big": "Yeroo tokkotti odeeffannoon baay'ee guddaa dha.",
        "slow_down": "Yeroo baay'ee walitti tuqxan. Maaloo sekondii muraasa eegaatii yaalaa.",
        "payment_not_found": "Kaffaltiin hin argamne.",
        "payment_cancelled": "Tole, kaffaltiin online sun haqameera. Karaa kaffaltii biraa filachuu dandeessu.",
        "payment_new": "Kaffaltii online haaraa waan jalqabdaniif, kun haqameera.",
        "overdue": "⏳ Dhiifama, ajajni <b>{code}</b> yeroo waadaa galle caalaa turaa jira. Hanga dandeenyu "
                   "saffisaan geessaa jirra. Yoo nu barbaaddan {phone} bilbilaa.",
    },
}


def t(lang: str | None, key: str, **kw) -> str:
    """A text from T_EXTRA in the customer's language (English if missing there), else from i18n.tr."""
    lang = lang if lang in T_EXTRA else "en"
    text = T_EXTRA[lang].get(key) or T_EXTRA["en"].get(key)
    if text is None:
        from i18n import tr
        return tr(lang, key, **kw)
    return text.format(**kw) if kw else text
