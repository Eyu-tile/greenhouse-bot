# GREEN HOUSE · Telegram ordering bot

*Refuel your sense.* An ordering assistant for GREEN HOUSE (Ferenj Arada, Jimma): customers browse the
menu with photos, order, pay and track delivery in Telegram. The kitchen gets every order in a staff group.

## What customers see

1. **Welcome**: the GREEN HOUSE banner, with buttons for Order now · Best sellers · Track order · Photo menu
   (opens the website inside Telegram) · Talk to us, plus Instagram / TikTok / channel links.
2. **Menu**: the 9 categories from the website, each with a designed cover. Every dish opens a designed
   card: the dish floating on the GREEN HOUSE frame, its name in giant type and its live price
   (M / L sizes for pizzas), plus quantity buttons and an ➕ Extras shortcut.
3. **Cart**, then a **drink suggestion** (Mango Juice, GH Shake, Bottle Soda). Customers can tap, or type
   things like "mango juice please, and no onions".
4. **Delivery or pickup**, then the address (with a "Same as last time" button) and phone number
   (one tap to share). The delivery fee can grow with the distance, and spots too far away are refused.
5. **Payment**: cash on delivery or pickup, telebirr / CBE transfer (the customer uploads the receipt
   screenshot or PDF right in the app, or sends it in the chat), or card if a provider is connected.
6. **Live updates**: accepted with a ready time, ready, rider on the way, delivered.
7. **Star rating**: 4–5 stars shows your social links. 1–3 stars tells the staff group and offers a chat.
   Customers rate the rider too.

In the Mini App customers also get: English, አማርኛ and Afaan Oromoo (the button at the top), a promo code
field, loyalty stamps, **order for later** (a time inside opening hours), saved places (Home / Work),
**past orders** with "Order again", a **Cancel** button until the restaurant accepts, and a 4-digit
**delivery code** to give the rider. Order updates in the chat follow the customer's language.
The Amharic and Oromo texts are a first draft: have a native speaker read `webapp/i18n.js` and `i18n.py`.

Typed messages work in Amharic, Afaan Oromo and English when an Anthropic API key is set.

## The team: owner, admin, kitchen, riders

Everyone on the team opens the same Mini App and sees the screen for their job (a **STAFF** button
appears for them, or they send `/staff` to the bot):

| Role | What they get |
|---|---|
| **Owner / admin** (cashier) | The live order board: New · Cooking · Ready · On the way · Done. Accept with a prep time or reject, view telebirr/CBE receipt screenshots, pick a rider, mark ready / delivered. Today's orders, sales and cash still to collect. Switch dishes off when they run out, open or close the shop, invite and remove team members. |
| **Kitchen** | Tickets to cook, big, with the notes in red and a countdown. One tap: READY. |
| **Rider** | Open delivery jobs (the first rider to tap gets it) and their own deliveries: address with a map button, tap-to-call the customer, cash to collect, Picked up → Delivered, and their cash total for the day. |

The bot also messages each person privately when something needs them: admins get every new order
(with quick accept buttons), the kitchen gets each accepted order, riders get delivery jobs with a
"Take" button. When a rider picks up the food, the customer gets the rider's name and phone number, and
customers can follow their order live in the app.

**Maps and live tracking** (free: OpenStreetMap through the Leaflet library, no Google key or card needed)

- Customers pin their door on a map at checkout ("My location" finds them), or share a location in the chat.
- When the rider sets off, the customer's tracker shows a live map: the rider's scooter moving towards
  their house, the distance and about how many minutes are left.
- Riders share their position two ways: from the app while it's open (it starts by itself when they head
  out), and as a Telegram **Live Location** in the bot chat (📎 → Location → Share My Live Location), which
  keeps updating with the phone in their pocket. The bot asks them for it when they pick up an order.
- Riders get a **Navigate** button that opens turn-by-turn directions in Google Maps (a plain link, free).
- Admins have a **Map** tab: every rider, every delivery, and the shop. Set the shop's location once there
  ("I'm at the shop: use my location"), so distances start from it.
- Customers only see a rider's position while that rider is bringing *their* order.

**Setting up the team**

1. Send `/myid` to the bot, put the number in `OWNER_IDS` (Render → Environment) and redeploy. You are now
   the owner. Several owners: separate the numbers with commas.
2. Open the app → STAFF → Team → "+ Rider" (or Kitchen, Admin) and send the link to that person. They
   open it, tap Start, and they're in. Each link works once, for 7 days. Only the owner can add admins.
3. Riders put their phone number in once, in their screen, so customers can call them.

## Running the shop day to day

**Riders sign up themselves.** Share `https://t.me/<your bot>?start=rider` (Team tab → Find riders, or
customers tap "Become a rider" in the app). It opens a one-page form in the app: their Telegram phone number
(one tap, it must be their own), vehicle, plate and a selfie. No ID documents. Owners and admins approve or reject in the Team tab or in the chat.
Riders switch **on / off duty** in their screen or with `/duty`; only riders on duty get jobs.

**Nothing gets forgotten.** Every minute the bot checks: a new order nobody accepted pings the admins
again, a late order gets an apology to the customer and a warning to the admins, a ready delivery with no
rider is flagged, and orders for later remind the kitchen when it's time to cook.

**Shop tab** (owner): opening hours (the shop opens and closes by itself), delivery fee by distance and
the furthest you deliver, fake-order protection (a first cash order needs the customer's Telegram phone
number, and a limit of open orders per customer), alarm times, order-for-later, loyalty reward and
**promo codes**. Admins can **block** a customer from an order card.

**Delivery code.** Each delivery has a 4-digit code the customer sees. The rider types it to mark the
order delivered (admins can mark it without one). The customer also gets "your rider is 2 minutes away".

**Cash.** The Map tab shows each rider's cash in hand; tap **Received ✓** when they hand it over.

**Stats tab**: today / 7 / 30 days, sales, average order, delivery time, ratings, top dishes, riders,
payments, and a CSV file of the orders sent to your chat (opens in Excel or Google Sheets). Owners get a
summary in the chat every night after closing.

**Menu tab**: change prices (sizes too), hide a dish, or add your own dish with a photo link. These sit on
top of the website menu and survive the sync.

**Chapa (online payments).** Optional. Put your secret key in `CHAPA_SECRET_KEY` (Render → Environment;
never in the chat) and customers get a "Pay online" option: telebirr, CBE Birr, M-Pesa or card. In the
Chapa dashboard set the webhook URL to `<your site>/chapa/webhook` and copy its secret into
`CHAPA_WEBHOOK_SECRET`. A test key (`CHASECK_TEST-…`) takes no real money. Every payment is checked with
Chapa itself before the order is made.

**Keep-awake.** Render's free plan sleeps after 15 minutes without visits. On Render the bot visits itself
every few minutes so alarms and the nightly summary keep running (`KEEP_AWAKE=0` turns that off).

## What the staff group sees

The staff group is optional now, and works as a backup log: every order is still posted there and its
buttons still work.


- An order card for each order: items, **kitchen notes in red**, address, phone, and how payment was made.
  For transfers, the receipt screenshot is posted under the card.
- Buttons: ✅ 15 / 25 / 40 min · ❌ Reject, then Mark ready, then Out for delivery, then Delivered. Each
  tap messages the customer. Accepting a transfer order marks it as paid, so check the receipt first.
- "Talk to us" chats: reply to a customer's message to answer them, and press **End chat** to hand them
  back to the bot.
- `/orders` re-posts every open order. `/syncmenu` reloads the menu from the website right away.

## The menu comes from your website

The bot reads `https://green-house-menu.vercel.app/api/menu` at start and every 10 minutes. To change
prices, photos or dishes, or to hide a dish, edit them on the website and the bot follows. The last good
copy is kept in `menu_snapshot.json`, so the bot keeps working if the website is down.

## The look

- `assets/banner.jpg` and `assets/covers/*.jpg`: the welcome banner and the category, best seller and drink
  covers.
- Dish cards are drawn by the bot (`cards.py`) from `assets/card_template.png`, the cut-out dish in
  `assets/cutouts/` and the price from the website. A card is redrawn by itself when a price or
  name changes. A dish added later on the website shows its normal photo until it gets a cut-out.
  To make cut-outs for new dishes, run `pip install rembg onnxruntime` once, then
  `python tools/make_cutouts.py`.
- Fonts: Orbitron and DM Sans (`assets/fonts`, free under the SIL Open Font License).

## Setup

```bash
pip install -r requirements.txt
```

```bash
cp .env.example .env
```

Fill in `.env`:
- `TELEGRAM_BOT_TOKEN`: from @BotFather.
- Staff group: add the bot to your staff group and, as the owner, send `/setgroup` there (it is saved at once,
  no restart). Or set `STAFF_CHAT_ID` to the number `/chatid` shows; a group chosen with `/setgroup` wins.
- `ANTHROPIC_API_KEY` (optional): lets the bot understand typed orders in Amharic, Afaan Oromo and English.

Then edit **`restaurant.json`**:
- `payments.transfer_accounts`: put your telebirr and CBE account numbers and holder names. A method
  stays hidden until its account number is filled in.
- `hours`: your opening hours (empty means they are not shown).
- `review_url`: a Google review link, if you have one.
- `delivery_fee` (0 = free) and `delivery_note`.
- `upsell.offer_items`: which drinks to suggest (product ids from the website, e.g. `juice-0`).

```bash
python bot.py
```

In @BotFather, `/setcommands` can be given:
```
menu - See the menu
cart - Your cart
track - Track your order
team - Talk to a person
help - Info & phone numbers
```

## The Mini App

On Render the bot also serves a Mini App: the whole menu as an app inside Telegram, opened
from the **Order** button next to the message box (set up automatically) or the "✨ Open the
GREEN HOUSE app" button on the welcome message. Customers browse dishes as cut-out cards,
pick sizes, get drink suggestions, add notes for the kitchen, choose delivery or pickup and
pay cash, telebirr/CBE transfer or card. Orders land in the staff group exactly like chat orders.

- `webapp/`: the page (HTML, CSS, JS; no build step). `webapp.py`: its menu feed and order API.
- Telegram signs each Mini App session with the bot token; the API checks that signature, so
  nobody can order in someone else's name.
- It needs the public https address, so it runs on Render, not in polling mode on a computer.
- Optional: in @BotFather → your bot → Bot Settings → Configure Mini App, set the URL
  `https://<your-service>.onrender.com/app` to also get an "Open app" button on the bot's profile.

## Hosting on Render (free)

On your own computer the bot asks Telegram for new messages ("polling"). On Render it runs as a
small website that Telegram calls ("webhook"), which it switches to by itself when Render's
`RENDER_EXTERNAL_URL` (or `WEBHOOK_URL`) is set. Render's free disk is wiped on every restart,
so orders and carts go in a free online database instead: Turso (`TURSO_DATABASE_URL` +
`TURSO_AUTH_TOKEN`) or Postgres (`DATABASE_URL`).

1. **Database:** create a free database at turso.tech (no card), in a European location. Copy its
   URL (`libsql://...`) and create a token.
2. **Code:** put this folder in a GitHub repository (without `.env`).
3. **Render:** New → Web Service → pick the repository, then:
   - Language: Python 3. Region: Frankfurt. Instance type: Free.
   - Build command: `pip install -r requirements.txt`
   - Start command: `python bot.py`
   - Health check path (Advanced): `/health`
   - Environment variables: `TELEGRAM_BOT_TOKEN`, `STAFF_CHAT_ID`, `TURSO_DATABASE_URL`, `TURSO_AUTH_TOKEN`,
     and optionally `ANTHROPIC_API_KEY`. (The Python version comes from `.python-version`.)
4. Stop the bot on your computer first. If both run, the one started last takes the messages:
   starting it on your computer turns the webhook off until Render restarts.

Without `TURSO_DATABASE_URL` (or `DATABASE_URL`) the bot logs a loud warning on Render: everything would be
lost on the next deploy. `/health` answers `ok` while the bot can work, and 503 when it can't reach its
database at all, so Render restarts or flags a service that lost its database.

### Busy evenings: how the bot keeps up

Everything runs in one process, so nothing may make it wait:

- **Database copy in memory.** With Turso, the bot keeps a copy of the whole database in memory. Reads
  (menus, order tracking, the staff screens) and writes are answered from it at once. A background
  thread sends each change on to Turso, in order, many in one round trip. If Turso is slow or away
  for a while, the bot keeps working: the changes wait and go out when it's back. After 3 minutes of
  waiting, the owners get a message. Don't redeploy then, or the waiting changes are lost.
  `DB_MEMORY_COPY=sync` makes each change wait for Turso instead; `DB_MEMORY_COPY=0` turns the copy off.
- **Deploys.** Render starts the new version before it stops the old one. Only one of them keeps a copy:
  the new one works straight against Turso until the old one has saved its last changes and stopped
  (or for 60 s at most), then loads its own. When stopping, the bot first sends its last messages and
  saves its last changes.
- **Edits by hand** in Turso's dashboard reach the bot's copy within 30 minutes, or straight away
  after a restart.
- **Telegram messages** go out in the background, so customers and staff get their answer without
  waiting for Telegram. They're spaced to stay under Telegram's limits: 25 a second, and 18 a minute
  into the staff group. At a big rush, cards in the staff group can run a few minutes behind. The staff
  screen in the Mini App is always up to date.

Measured on a test copy with Telegram's limits and a 20 ms database: 100 orders placed at the same
moment were all saved in 0.2 s with different order numbers. 500 people opening the app in 10 seconds
waited 7 ms (half of them) and under 25 ms (95 in 100). Render's free plan has a tenth of a CPU, which
is plenty for an ordinary busy evening (a few hundred people in the app). For big rushes,
Starter (half a CPU) gives five times the room. The bot is built to run as one instance, so it scales
with a bigger plan, not with more instances.

Render's free service sleeps after 15 minutes without messages and takes about a minute to wake
up. Telegram keeps the messages and delivers them once it's awake. To keep it awake, have a free
pinger such as cron-job.org open `https://<your-service>.onrender.com/health` every 10 minutes.
One service running all month fits in Render's 750 free hours.

## Files

| File | What it is |
|---|---|
| `bot.py` | Telegram handlers: customer flow, kitchen buttons, human chat |
| `staff.py` | The team: roles, invites, the order rules every screen shares, private messages to staff |
| `screens.py` | Every message and button layout |
| `menu.py`, `menu_source.py` | Reads the website menu and keeps it in sync |
| `restaurant.json` | Your details: phones, address, payments, drink suggestions |
| `ai.py` | Understands typed messages (Claude, with a keyword fallback) |
| `db.py`, `turso.py` | Carts, orders, ratings (SQLite file, Turso, or Postgres) |
| `webapp.py`, `webapp/` | The Mini App and its API (`app.js` for customers, `staff.js` for the team, `vendor/` the Leaflet map library) |
| `cards.py` | Draws the designed dish cards |
| `assets/` | Banner, covers, dish cut-outs, card template, fonts |

Run the tests with `pip install -r requirements-dev.txt` and then `python -m pytest -q`.
