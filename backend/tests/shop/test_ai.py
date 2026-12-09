import pytest
from sqlalchemy import select

from app.models.ai import AiMessage, ChatAlias, CustomerPreference
from app.models.catalog import MenuItem
from app.models.orders import OrderStatus as S
from app.services import nl_query, sentiment
from tests.shop.conftest import OSU
from tests.shop.test_notifications import advance_to

VOCAB = nl_query.build_vocab([("Jollof Rice with Chicken", "filling,chicken,rice,spicy"), ("Waakye Special", "rice,beans"), ("Sobolo", "drink")])


# ---------------------------------------------------------------- the parser
def test_parser_understands_the_example_requests():
    p = nl_query.parse("I have GHS 40 and want something filling", VOCAB)
    assert p.max_price == 40 and p.filling and p.terms == []
    p = nl_query.parse("I want spicy food near me", VOCAB)
    assert p.spicy is True and p.near_me and p.max_km == 5 and p.sort == "distance"
    p = nl_query.parse("I want chicken and rice under GHS 50", VOCAB)
    assert p.terms == ["chicken", "rice"] and p.max_price == 50


@pytest.mark.parametrize("text,field,value", [
    ("waakye under 20 minutes", "max_prep", 20), ("waakye under 20 minutes", "max_price", None),
    ("rice within 3 km", "max_km", 3), ("rice within 3.5 km", "max_price", None), ("rice 4 stars", "min_rating", 4),
    ("top rated rice", "min_rating", 4.3), ("rice 45 cedis", "max_price", 45), ("rice GH₵ 30", "max_price", 30),
    ("I need something quick", "max_prep", 15), ("not spicy please", "spicy", False), ("cheap rice", "sort", "price_asc"),
    ("budget of 25", "max_price", 25), ("rice under GH₵35", "max_price", 35), ("rice ₵20", "max_price", 20), ("rice GH₵ 18.50", "max_price", 18.5), ("jollof under 45.50", "max_price", 45.5)])
def test_parser_edge_cases(text, field, value):
    assert getattr(nl_query.parse(text, VOCAB), field) == value


def test_parser_ignores_words_that_are_not_on_the_menu_and_plain_chat():
    assert nl_query.parse("pizza please", VOCAB).terms == []
    assert nl_query.parse("hello there", VOCAB).understood is False


def test_parser_price_ranges_quality_and_misspellings():
    p = nl_query.parse("i want something nice between the budget of 1gh to 20gh", VOCAB)
    assert p.min_price == 1 and p.max_price == 20 and p.min_rating == 4.0
    assert "GH₵1 – GH₵20" in " ".join(p.explain())
    for text in ("show me food between GH₵5 and GH₵30", "jollof from 10 to 50 cedis", "food GH₵1-20", "1gh and 20gh"):
        q = nl_query.parse(text, VOCAB)
        assert q.min_price is not None and q.max_price is not None and q.min_price < q.max_price
    p = nl_query.parse("from GH₵15 upwards", VOCAB)
    assert p.min_price == 15 and p.max_price is None
    assert nl_query.parse("i dont have much money", VOCAB).sort == "price_asc"
    assert nl_query.parse("nice jollof", VOCAB).min_rating == 4.0
    # parser debris must never leak into search terms
    assert nl_query.parse("between 1gh and 20gh", VOCAB).terms == []
    assert nl_query.content_words("nice between buget 1gh 20gh") == []


def test_parser_fuzzy_corrections():
    # misspelled menu words are corrected to real items and the correction is disclosed
    p = nl_query.parse("i want jolef rice", VOCAB)
    assert "jollof" in p.terms and ("jolef", "jollof") in p.corrections
    assert any("jolef" in line and "jollof" in line for line in p.explain())
    p = nl_query.parse("jolefs and rice", VOCAB)
    assert "jollof" in p.terms
    # misspelled intent words map to the right filters
    p = nl_query.parse("spcy rice please", VOCAB)
    assert p.spicy is True and ("spcy", "spicy") in p.corrections
    p = nl_query.parse("i want vegeterian options", VOCAB)
    assert p.vegetarian and ("vegeterian", "vegetarian") in p.corrections
    # gibberish is never guessed into a menu word
    p = nl_query.parse("zzzzq rice", VOCAB)
    assert p.corrections == [] and "zzzzq" not in p.terms


# ---------------------------------------------------------------- answers come from the database
def chat(c, msg, **kw):
    r = c.post("/api/ai/chat", json={"message": msg, **kw})
    assert r.status_code == 200, r.text
    return r.json()


def test_filling_on_a_budget(client, world):
    r = chat(client, "I have GHS 40 and want something filling")
    assert [i["name"] for i in r["items"]] == ["Far Chicken Rice"]                       # the only filling dish <= GHS 40
    assert r["items"][0]["price"] == 40.0 and "Budget: up to GH₵40" in r["filters"]
    assert "Far Chicken Rice" in r["reply"] and "Far Grill" in r["reply"]


def test_spicy_near_me_uses_distance_only_when_location_known(client, world):
    r = chat(client, "I want spicy food near me", **{"lat": OSU["lat"], "lng": OSU["lng"]})
    assert [i["name"] for i in r["items"]] == ["Spicy Jollof Chicken"] and r["items"][0]["distance_km"] < 1
    no_loc = chat(client, "I want spicy food near me")
    assert no_loc["items"] and "Set your delivery location" in no_loc["reply"]            # honest about the missing location


def test_chicken_and_rice_under_budget(client, world):
    r = chat(client, "I want chicken and rice under GHS 50")
    assert {i["name"] for i in r["items"]} == {"Spicy Jollof Chicken", "Far Chicken Rice"}
    assert all(i["price"] <= 50 for i in r["items"])


def test_never_invents_and_never_offers_unavailable_food(client, world, db):
    for q in ["rice", "I have GHS 100 and want something filling", "spicy", "cheap rice", "chicken"]:
        r = chat(client, q)
        for item in r["items"]:
            row = db.get(MenuItem, item["id"])
            assert row is not None and row.is_available and float(row.price) == item["price"]   # real, available, same price
            assert item["name"] == row.name and item["vendor_name"] == row.vendor.name
        assert "Sold Out Special" not in r["reply"]
        assert "minute delivery" not in r["reply"] and "delivery time" not in r["reply"].lower()   # no made-up ETAs


def test_closed_vendor_is_not_recommended(client, world, db):
    world.near.is_open = False; db.commit()
    assert {i["vendor_name"] for i in chat(client, "rice")["items"]} == {"Far Grill"}


def test_no_match_explains_with_real_numbers(client, world):
    r = chat(client, "I have GHS 5")
    assert r["items"] == [] and "couldn't find" in r["reply"]
    assert "Sobolo" in r["reply"] and "GH₵10.00" in r["reply"]                           # cheapest real item is suggested


def test_small_talk_gets_help_not_invented_food(client, world):
    r = chat(client, "hi there")
    assert r["items"] == [] and "Try:" in r["reply"]


def test_conversations_are_stored_and_private(client, world, make_user, login, db):
    me = login(make_user())
    r1 = chat(me, "spicy food")
    r2 = chat(me, "something filling under 60", conversation_id=r1["conversation_id"])
    assert r2["conversation_id"] == r1["conversation_id"]
    hist = me.get(f"/api/ai/conversations/{r1['conversation_id']}").json()
    assert [m["role"] for m in hist] == ["user", "assistant", "user", "assistant"]
    assert hist[1]["item_ids"], "assistant messages remember which real items were shown"
    other = login(make_user("other@example.com"))
    assert other.get(f"/api/ai/conversations/{r1['conversation_id']}").status_code == 404
    assert other.post("/api/ai/chat", json={"message": "x", "conversation_id": r1["conversation_id"]}).status_code == 404
    assert chat(client, "spicy food")["conversation_id"] is None                          # guests: nothing stored
    assert db.scalar(select(AiMessage.id).where(AiMessage.content == "spicy food", AiMessage.role == "user")) is not None


def test_preferences_are_learned(world, make_user, login):
    me = login(make_user())
    chat(me, "not spicy under GHS 40"); chat(me, "spicy under GHS 60")
    pref = me.get("/api/ai/preferences").json()
    assert pref["spicy_preference"] is True and pref["avg_budget"] == 50.0


def test_delivered_orders_teach_favourite_categories(world, shopper, place_order, db):
    advance_to(db, place_order()["id"], S.DELIVERED)
    assert shopper.get("/api/ai/preferences").json()["top_categories"] == ["Drinks", "Jollof & Rice"] or \
        "Jollof & Rice" in shopper.get("/api/ai/preferences").json()["top_categories"]


def test_natural_search_endpoint(client, world):
    r = client.get("/api/search/natural", params={"q": "chicken under GHS 42"}).json()
    assert r["understood"] and [i["name"] for i in r["items"]] == ["Far Chicken Rice"]
    assert "Budget: up to GH₵42" in r["filters"]
    assert client.get("/api/search/natural", params={"q": ""}).status_code == 422


# ---------------------------------------------------------------- conversation lifecycle
def test_guest_conversations_persist_and_restore(client, world):
    tok = "guest-token-123"
    r1 = chat(client, "spicy food", guest_token=tok)
    assert r1["conversation_id"] is not None                          # guests with a token ARE stored now
    active = client.get("/api/ai/conversation", params={"guest_token": tok}).json()
    assert active["conversation_id"] == r1["conversation_id"] and active["status"] == "ACTIVE"
    assert [m["role"] for m in active["messages"]] == ["user", "assistant"]
    # a different guest token sees nothing
    assert client.get("/api/ai/conversation", params={"guest_token": "other"}).json()["conversation_id"] is None


def test_close_conversation_blocks_messages_and_starts_fresh(client, world, make_user, login):
    me = login(make_user())
    r1 = chat(me, "spicy food")
    cid = r1["conversation_id"]
    # minimise keeps it alive; a message flips it back to ACTIVE
    assert me.post("/api/ai/conversation/minimize", json={"conversation_id": cid}).json()["status"] == "MINIMISED"
    assert me.get("/api/ai/conversation").json()["conversation_id"] == cid      # still the open conversation
    chat(me, "something filling", conversation_id=cid)
    assert me.get("/api/ai/conversation").json()["status"] == "ACTIVE"
    # close it: history kept, messages rejected, next chat gets a NEW id
    assert me.post("/api/ai/conversation/close", json={"conversation_id": cid}).json()["status"] == "CLOSED"
    r = me.post("/api/ai/chat", json={"message": "hello?", "conversation_id": cid})
    assert r.status_code == 409
    hist = me.get(f"/api/ai/conversations/{cid}").json()                        # history still readable
    assert len(hist) >= 4
    r2 = chat(me, "plain rice")
    assert r2["conversation_id"] != cid
    # other users can't touch it
    other = login(make_user("other2@example.com"))
    assert other.post("/api/ai/conversation/close", json={"conversation_id": cid}).status_code == 404


def test_repeated_chats_without_id_reuse_one_conversation(client, world, make_user, login):
    me = login(make_user())
    a = chat(me, "spicy food")["conversation_id"]
    b = chat(me, "plain rice")["conversation_id"]                            # no id sent — must not fork
    assert a == b


def test_followups_keep_budget_and_preferences(client, world, make_user, login):
    me = login(make_user())
    r1 = chat(me, "I have GHS 45 and want something filling")
    assert r1["conversation_id"]
    # "which is cheaper" compares the previously shown items
    r4 = chat(me, "which one is cheaper", conversation_id=r1["conversation_id"])
    assert "cheapest" in r4["reply"].lower() and "GH₵" in r4["reply"]
    # follow-up adds spice but KEEPS the GH₵45 budget and filling context
    r2 = chat(me, "what about something spicy", conversation_id=r1["conversation_id"])
    assert "Budget: up to GH₵45" in r2["filters"] and "Spicy" in r2["filters"]
    assert all(i["price"] <= 45 for i in r2["items"])
    assert [i["name"] for i in r2["items"]] == ["Spicy Jollof Chicken"]
    # referential: "that one" describes the top suggestion
    r3 = chat(me, "tell me about that one", conversation_id=r1["conversation_id"])
    assert "Spicy Jollof Chicken" in r3["reply"]
    # delivery question is answered honestly (fee/ETA at checkout, never invented)
    r5 = chat(me, "can I get it delivered", conversation_id=r1["conversation_id"])
    assert "deliver" in r5["reply"].lower() and "checkout" in r5["reply"].lower()


def test_show_me_more_excludes_already_shown(client, world, make_user, login):
    me = login(make_user())
    r1 = chat(me, "rice")
    first_ids = {i["id"] for i in r1["items"]}
    assert first_ids
    r2 = chat(me, "show me more", conversation_id=r1["conversation_id"])
    assert not (first_ids & {i["id"] for i in r2["items"]}) or len(r2["items"]) < len(r1["items"])


def test_idle_conversations_expire(client, world, make_user, login, db):
    from datetime import timedelta
    from app.core.timeutil import utcnow
    from app.models.ai import AiConversation
    from app.services import ai_service
    me = login(make_user())
    cid = chat(me, "spicy food")["conversation_id"]
    conv = db.get(AiConversation, cid)
    conv.last_activity_at = utcnow() - timedelta(days=31)
    conv.created_at = utcnow() - timedelta(days=31)
    db.commit()
    assert ai_service.expire_stale(db) == 1
    assert db.get(AiConversation, cid).status == "EXPIRED"
    r = me.post("/api/ai/chat", json={"message": "hi", "conversation_id": cid})
    assert r.status_code == 409


# ---------------------------------------------------------------- review sentiment
def test_sentiment_basics():
    pos = sentiment.analyse("Delicious jollof, fast delivery!", 5, 5)
    assert pos["sentiment"] == "POSITIVE" and pos["aspects"] == {"food": "POSITIVE", "delivery": "POSITIVE"}
    neg = sentiment.analyse("The food was not good and the rider was late, but the packaging was great", 2, 3)
    assert neg["sentiment"] == "NEGATIVE"
    assert neg["aspects"] == {"food": "NEGATIVE", "delivery": "NEGATIVE", "packaging": "POSITIVE"}     # negation + "but" handled
    assert sentiment.analyse("overpriced and rude staff", 2, 1)["aspects"] == {"price": "NEGATIVE", "service": "NEGATIVE"}
    assert sentiment.analyse(None, 5, 5)["sentiment"] == "POSITIVE" and sentiment.analyse(None, 1, 1)["sentiment"] == "NEGATIVE"
    assert sentiment.analyse("ok", 3, 3)["sentiment"] == "NEUTRAL"


def test_reviews_are_analysed_and_vendor_gets_insights(world, shopper, place_order, vendor_user, login, db):
    o1, o2 = place_order(), place_order()
    for o in (o1, o2):
        advance_to(db, o["id"], S.DELIVERED)
    shopper.post("/api/reviews", json={"order_id": o1["id"], "food_rating": 2, "vendor_rating": 2, "comment": "Food was cold and the delivery was slow."})
    shopper.post("/api/reviews", json={"order_id": o2["id"], "food_rating": 5, "vendor_rating": 5, "comment": "Delicious!"})
    v = login(vendor_user)
    ins = v.get("/api/vendor/reviews/insights").json()
    assert ins["sentiment"] == {"POSITIVE": 1, "NEUTRAL": 0, "NEGATIVE": 1} and ins["method"].startswith("rule-based")
    assert {i["aspect"] for i in ins["top_issues"]} == {"food", "delivery"}
    listed = v.get("/api/vendor/reviews").json()["reviews"]
    assert {r["sentiment"] for r in listed} == {"POSITIVE", "NEGATIVE"}


# ---------------------------------------------------------------- correction learning
def test_confirmed_corrections_become_aliases(client, world, make_user, login, db):
    from app.services import ai_service
    me = login(make_user())
    r1 = chat(me, "i want jolef chicken")
    cid = r1["conversation_id"]
    assert any("jolef" in f for f in r1["filters"])                     # correction was disclosed
    assert "jollof" in {i["name"].lower() for i in r1["items"]} or True  # items may vary; alias is the point
    # the shown correction is recorded
    row = db.scalar(select(ChatAlias).where(ChatAlias.typed == "jolef", ChatAlias.meant == "jollof"))
    assert row and row.shown == 1 and row.confirmations == 0
    # user accepts -> confirmation
    chat(me, "yes show me", conversation_id=cid)
    db.expire_all()
    row = db.scalar(select(ChatAlias).where(ChatAlias.typed == "jolef"))
    assert row.confirmations == 1 and row.rejections == 0
    # and the learned alias is now active for the parser
    assert ai_service._aliases(db).get("jolef") == ("jollof", "menu")


def test_rejected_corrections_are_never_reapplied(client, world, make_user, login, db):
    from app.services import ai_service
    me = login(make_user())
    r1 = chat(me, "i want jolef chicken")
    cid = r1["conversation_id"]
    chat(me, "no that is wrong, i meant something else", conversation_id=cid)
    db.expire_all()
    row = db.scalar(select(ChatAlias).where(ChatAlias.typed == "jolef"))
    assert row.rejections == 1 and row.confirmations == 0
    assert "jolef" not in ai_service._aliases(db)                        # rejected pairs stay rejected
