from pathlib import Path

from ai import rule_based
from menu import build_menu, load_menu_file, load_restaurant

ROOT = Path(__file__).resolve().parent.parent
RESTAURANT = load_restaurant(ROOT / "restaurant.json")
MENU = load_menu_file(RESTAURANT, ROOT / "menu_snapshot.json")


def test_menu_from_website():
    assert [c.name for c in MENU.categories] == ["Breakfast", "Sandwiches", "Burger", "Pizza", "Snacks",
                                                 "Shake", "Juice", "Beverage", "Extra"]
    assert len(MENU.items) == 93
    assert all(i.photo.startswith("https://") for i in MENU.items)
    assert [i.name for i in MENU.best_sellers] == ["Special Omelette"]


def test_money_and_totals():
    cart = {"burger-3": 2, "juice-0": 1}
    assert MENU.subtotal(cart) == 144000
    assert MENU.total(cart, delivery=True) == 144000  # free delivery
    assert MENU.money(144000) == "ETB 1,440"
    assert MENU.money(8550) == "ETB 85.50"


def test_sizes_and_invalid_keys():
    assert MENU.resolve("pizza-0:l") == ("Green Double Beef Pizza (Large)", 120000, "pizza")
    assert MENU.resolve("pizza-0") is None  # needs a size
    assert MENU.resolve("burger-3:l") is None
    assert MENU.resolve("nope") is None


def test_unpublished_products_are_hidden():
    data = {"categories": [{"name": "Burger", "displayOrder": 0, "published": True, "photo": ""}],
            "products": [
                {"id": "a", "name": "On", "category": "Burger", "price": [100], "published": True, "displayOrder": 1},
                {"id": "b", "name": "Off", "category": "Burger", "price": [100], "published": False, "displayOrder": 0},
            ]}
    m = build_menu(RESTAURANT, data)
    assert [i.id for i in m.items] == ["a"]


def test_drink_suggestion_rules():
    assert MENU.should_offer_upsell({"burger-3": 1})
    assert MENU.should_offer_upsell({"pizza-0:m": 1})
    assert not MENU.should_offer_upsell({"burger-3": 1, "juice-0": 1})  # already has a drink
    assert not MENU.should_offer_upsell({"beverage-2": 1})
    assert [i.id for i in MENU.upsell_offers()] == ["juice-0", "shake-0", "beverage-1"]


def test_rules_yes_and_note():
    it = rule_based("Yes please! And no onions", "upsell", MENU)
    assert it.upsell == "accept" and it.notes == "No onions"


def test_rules_named_drink():
    it = rule_based("mango juice please, and no onions", "upsell", MENU)
    assert [l.item_id for l in it.add_items] == ["juice-0"]
    assert it.notes == "No onions"


def test_rules_no_thanks_is_not_a_note():
    it = rule_based("no thanks", "upsell", MENU)
    assert it.upsell == "decline" and it.notes == ""


def test_rules_amharic_yes_no():
    assert rule_based("አዎ", "upsell", MENU).upsell == "accept"
    assert rule_based("አይ", "upsell", MENU).upsell == "decline"


def test_rules_longest_name_wins():
    it = rule_based("2 cheese burgers and a special cheese burger", "idle", MENU)
    assert sorted((l.item_id, l.qty) for l in it.add_items) == [("burger-2", 2), ("burger-3", 1)]


def test_rules_address_and_phone():
    assert rule_based("Ferenj Arada, near the mosque", "address", MENU).address == "Ferenj Arada, near the mosque"
    assert rule_based("0917 22 66 55", "phone", MENU).phone == "0917226655"


def test_dish_card_follows_price_changes(tmp_path):
    from dataclasses import replace

    from cards import CardMaker
    cm = CardMaker(ROOT / "assets", tmp_path)
    item = MENU.item("burger-3")
    first = cm.card_for(MENU, item)
    assert first and first == cm.card_for(MENU, item)  # cached
    cheaper = replace(item, price=item.price - 1000)
    second = cm.card_for(MENU, cheaper)
    assert second and second != first


def test_dish_without_cutout_uses_website_photo(tmp_path):
    from dataclasses import replace

    from cards import CardMaker
    new_dish = replace(MENU.item("burger-3"), id="burger-99", photo="https://example.com/new.jpg")
    assert CardMaker(ROOT / "assets", tmp_path).card_for(MENU, new_dish) == ""
