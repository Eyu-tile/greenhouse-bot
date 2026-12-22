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
        "receipt_none": "There's no transfer waiting for a receipt. Please place your order again.",
        "receipt_from_app": "🧾 Your payment receipt, sent from the app.",
        "bad_file": "Please choose a photo (or PDF) of the receipt, smaller than 3 MB.",
        "not_receipt": "This doesn't look like a telebirr or CBE payment. Please upload the full screenshot of "
                       "the \"Successful\" screen in your telebirr or CBE app, or of the USSD message "
                       "(*889# / *127#): not a photo or a cut-out part.",
        "bad_photo": "Please choose a photo of yourself, smaller than 3 MB.",
        "rider_already": "You're already on the GREEN HOUSE team.",
        "rider_pending": "Your rider application is already with the team. We'll message you soon.",
        "rider_phone": "Please share your phone number from Telegram first (one tap).",
        "rider_vehicle": "Please choose how you'll deliver.",
        "rider_plate": "Please type your plate number, e.g. 3-A12345.",
        "slow_down": "Too many taps in a row. Please wait a few seconds and try again.",
        "rider_wait": "We couldn't take your application this time. You can apply again after {date}.",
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
        "receipt_none": "ደረሰኝ የሚጠብቅ ዝውውር የለም። እባክዎ እንደገና ያዝዙ።",
        "receipt_from_app": "🧾 ከመተግበሪያው የተላከ የክፍያ ደረሰኝዎ።",
        "bad_file": "እባክዎ ከ3 MB ያነሰ የደረሰኝ ፎቶ (ወይም PDF) ይምረጡ።",
        "not_receipt": "ይህ የቴሌብር ወይም የCBE ክፍያ አይመስልም። እባክዎ ከቴሌብር ወይም ከCBE መተግበሪያዎ "
                       "የ\"Successful\" ገጹን ወይም የUSSD መልእክቱን (*889# / *127#) ሙሉ ስክሪንሾት ይላኩ፤ "
                       "ፎቶ ወይም የተቆረጠ ክፍል አይሁን።",
        "bad_photo": "እባክዎ ከ3 MB ያነሰ የራስዎን ፎቶ ይምረጡ።",
        "rider_already": "አስቀድመው የGREEN HOUSE ቡድን አባል ነዎት።",
        "rider_pending": "የአሽከርካሪ ማመልከቻዎ አስቀድሞ ለቡድኑ ደርሷል። በቅርቡ መልእክት እንልክልዎታለን።",
        "rider_phone": "እባክዎ መጀመሪያ ስልክ ቁጥርዎን ከቴሌግራም ያጋሩ (አንድ ንክኪ)።",
        "rider_vehicle": "እባክዎ እንዴት እንደሚያደርሱ ይምረጡ።",
        "rider_plate": "እባክዎ የሰሌዳ ቁጥርዎን ይጻፉ፣ ለምሳሌ 3-A12345።",
        "slow_down": "በጣም ብዙ ጊዜ ተጫኑ። እባክዎ ጥቂት ሰከንዶች ቆይተው ይሞክሩ።",
        "rider_wait": "በዚህ ጊዜ ማመልከቻዎን መቀበል አልቻልንም። ከ{date} በኋላ እንደገና ማመልከት ይችላሉ።",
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
        "receipt_none": "Dabarsi nagahee eegu hin jiru. Maaloo irra deebi'aa ajajaa.",
        "receipt_from_app": "🧾 Nagahee kaffaltii keessanii, appii irraa ergame.",
        "bad_file": "Maaloo suuraa (ykn PDF) nagahee 3 MB gadi ta'e filadhaa.",
        "not_receipt": "Kun kaffaltii telebirr ykn CBE hin fakkaatu. Maaloo screenshot guutuu fuula \"Successful\" "
                       "appii telebirr ykn CBE keessanii, ykn ergaa USSD (*889# / *127#) ergaa; suuraa ykn kutaa "
                       "muraame miti.",
        "bad_photo": "Maaloo suuraa keessanii 5 MB gadi ta'e filadhaa.",
        "rider_already": "Duraanuu garee GREEN HOUSE keessa jirtu.",
        "rider_pending": "Iyyannoon geessaa keessanii duraanuu garee biratti argama. Dhiyootti isin quunnamna.",
        "rider_phone": "Maaloo jalqaba lakkoofsa bilbilaa keessan Telegram irraa qoodaa (tuqaa tokko).",
        "rider_vehicle": "Maaloo akkamitti akka geessitan filadhaa.",
        "rider_plate": "Maaloo lakkoofsa gabatee keessanii barreessaa, fkn 3-A12345.",
        "slow_down": "Yeroo baay'ee walitti tuqxan. Maaloo sekondii muraasa eegaatii yaalaa.",
        "rider_wait": "Yeroo kana iyyannoo kee fudhachuu hin dandeenye. Erga {date} booda irra deebitee iyyachuu dandeessa.",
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
