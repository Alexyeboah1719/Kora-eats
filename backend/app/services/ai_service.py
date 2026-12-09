"""The food assistant. Understands a request with nl_query, then answers ONLY from database rows.
It never invents vendors, meals, prices, availability or delivery times: it states prep time (a stored
value) and distance (computed) and nothing it can't back up."""
import re
from datetime import datetime, timedelta
from decimal import Decimal
from fastapi import HTTPException
from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.money import cedis
from app.core.timeutil import utcnow
from app.models.ai import AiConversation, AiMessage, ChatAlias, CustomerPreference
from app.models.catalog import Category, MenuItem
from app.models.orders import Order, OrderStatus
from app.models.user import User
from app.services import catalog_service as cat
from app.services import nl_query, order_events, food_taxonomy as tx
from app.services.meal_customization import parse_customization, explain_customization
from app.services.ingredient_qa import answer_ingredient_question
from app.services.alternative_finder import find_alternatives, format_alternatives
from app.services.preference_learning import get_user_profile_summary, suggest_based_on_profile

# Local copy of STOP words for fallback search
STOP = {"and", "the", "with", "for", "want", "need", "get", "give", "show", "something", "some", "any", "food", "meal", "meals",
        "eat", "eating", "have", "can", "you", "please", "near", "nearby", "under", "below", "than", "less", "over", "from",
        "that", "this", "now", "today", "me", "my", "i", "im", "ghs", "cedis", "cedi", "like", "good", "best", "find", "order", "plate",
        "hi", "hello", "hey", "how", "are", "doing", "up", "whats", "what's", "morning", "afternoon", "evening", "greetings",
        "suggest", "suggestion", "time", "budget"}

HELP = ("I can help you find the perfect meal from our vendors! Try:\n"
        "- \"I have GH₵40 and want something filling\"\n"
        "- \"Spicy food near me\"\n"
        "- \"Chicken and rice under GH₵50\"\n"
        "- \"I want waakye with extra spaghetti, less pepper\"\n"
        "- \"Show me vegetarian options\"\n"
        "- \"Quick meals within 15 minutes\"\n\n"
        "I understand budget, food type, spice level, distance, rating, prep time, and customizations. Just tell me what you're craving!")

# Currency conversion rates (GHS as base)
CURRENCY_RATES = {
    "ghs": 1.0,
    "ghc": 1.0,
    "cedi": 1.0,
    "cedis": 1.0,
    "gh₵": 1.0,
    "usd": 15.5,
    "dollar": 15.5,
    "dollars": 15.5,
    "$": 15.5,
    "eur": 16.8,
    "euro": 16.8,
    "euros": 16.8,
    "€": 16.8,
    "gbp": 19.6,
    "pound": 19.6,
    "pounds": 19.6,
    "£": 19.6,
}


def detect_greeting(text: str) -> str | None:
    """Detect common greetings and return a friendly response."""
    text_lower = text.lower().strip()
    greetings = {
        r"^(hi|hello|hey|hi there|hello there|hey there|greetings|good morning|good afternoon|good evening|good day)[.!]*$": None,
        r"^(how are you|how are you doing|how's it going|what's up|whats up|wassup|sup|how do you do)[.!]*$": None,
        r"^(morning|afternoon|evening)[.!]*$": None,
    }
    
    suggestions = ' Try: "jollof under GH₵50", "spicy options near me", or ask me to customize a dish.'
    for pattern, _ in greetings.items():
        if re.match(pattern, text_lower):
            hour = datetime.now().hour
            if hour < 12:
                return "Good morning! I'm here to help you find the perfect meal. What are you craving today?" + suggestions
            elif hour < 17:
                return "Good afternoon! Hungry? Tell me what you're in the mood for, and I'll find you something great." + suggestions
            else:
                return "Good evening! Looking for dinner? I can help you find the perfect meal. What's on your mind?" + suggestions
    
    # Check for conversational greetings
    if re.search(r"\b(hi|hello|hey)\b", text_lower) and len(text_lower.split()) <= 5:
        hour = datetime.now().hour
        if hour < 12:
            return "Good morning! I'm here to help you find the perfect meal. What are you craving today?" + suggestions
        elif hour < 17:
            return "Good afternoon! Hungry? Tell me what you're in the mood for, and I'll find you something great." + suggestions
        else:
            return "Good evening! Looking for dinner? I can help you find the perfect meal. What's on your mind?" + suggestions
    
    return None


def convert_to_ghs(text: str) -> tuple[str, float | None]:
    """Extract and convert currency amount to GHS. Returns (text_without_currency, amount_in_ghs)."""
    # Pattern: number followed by currency symbol or name
    patterns = [
        r"(\d+(?:\.\d+)?)\s*([$\€£])",  # $10, €20, £5
        r"([$\€£])\s*(\d+(?:\.\d+)?)",  # $10, €20, £5
        r"(\d+(?:\.\d+)?)\s*(usd|eur|gbp|dollar|dollars|euro|euros|pound|pounds)\b",
        r"(\d+(?:\.\d+)?)\s*(ghs|ghc|cedi|cedis|gh₵)\b",
    ]
    
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            # Extract number and currency
            if match.groups()[0].isdigit() or (match.groups()[0].replace('.', '', 1).isdigit()):
                num_str = match.groups()[0]
                curr_str = match.groups()[1].lower()
            else:
                num_str = match.groups()[1]
                curr_str = match.groups()[0].lower()
            
            amount = float(num_str)
            rate = CURRENCY_RATES.get(curr_str, 1.0)
            ghs_amount = amount * rate
            
            # Remove the currency pattern from text
            clean_text = re.sub(pattern, f"{ghs_amount:.2f} GHS", text, flags=re.IGNORECASE)
            return clean_text, ghs_amount
    
    return text, None


def evaluate_math(text: str) -> tuple[str, float | None]:
    """Evaluate simple math expressions in text (e.g., "20 + 10", "50 - 5")."""
    # Pattern for simple math: number operator number
    math_pattern = r"(\d+(?:\.\d+)?)\s*([\+\-\*\/])\s*(\d+(?:\.\d+)?)"
    matches = list(re.finditer(math_pattern, text))
    
    if not matches:
        return text, None
    
    result_text = text
    total = None
    
    for match in reversed(matches):  # Process in reverse to maintain positions
        num1 = float(match.group(1))
        op = match.group(2)
        num2 = float(match.group(3))
        
        if op == '+':
            result = num1 + num2
        elif op == '-':
            result = num1 - num2
        elif op == '*':
            result = num1 * num2
        elif op == '/':
            result = num1 / num2 if num2 != 0 else 0
        else:
            continue
        
        total = result
        result_text = result_text[:match.start()] + f"{result:.2f}" + result_text[match.end():]
    
    return result_text, total


def enhance_response(reply: str, items: list, budget: float | None = None) -> str:
    """Make the response more conversational and helpful."""
    if not items:
        return reply
    
    # Add helpful context
    if budget and len(items) > 0:
        cheapest = min(items, key=lambda i: i.price)
        if cheapest.price <= budget:
            reply += f" Great news! There are options within your budget."
    
    # Add variety suggestion
    if len(items) >= 3:
        reply += f" I found {len(items)} different options for you to choose from."
    
    # Add helpful tips based on what was found
    if any("spicy" in (i.tags or "") for i in items):
        reply += " Some of these have a nice kick to them!"
    if any("vegetarian" in (i.tags or "") for i in items):
        reply += " I've included some vegetarian options too."
    
    # Add call to action
    reply += " Would you like to see more details about any of these, or shall I help you with something else?"
    
    return reply


def get_time_context() -> str:
    """Get a simple time-based context message."""
    hour = datetime.now().hour
    if 5 <= hour < 11:
        return "Since it's morning, I've focused on breakfast options"
    elif 11 <= hour < 14:
        return "Since it's lunchtime, I've focused on lunch options"
    elif 14 <= hour < 17:
        return "Since it's afternoon, I've focused on snacks and light meals"
    elif 17 <= hour < 22:
        return "Since it's evening, I've focused on dinner options"
    else:
        return ""  # Late night - no special message


def _vocab(db: Session) -> set[str]:
    visible = cat.public_vendors_query().subquery()
    rows = db.execute(select(MenuItem.name, MenuItem.tags).where(MenuItem.vendor_id.in_(select(visible.c.id)))).all()
    cats = db.execute(select(Category.name, Category.slug).where(Category.is_active)).all()
    return nl_query.build_vocab([(a, b) for a, b in rows] + [(a, "") for a, _ in cats])


def _aliases(db: Session) -> dict[str, tuple[str, str]]:
    """Learned 'did you mean' corrections that users actually confirmed. Rejected pairs are
    excluded so a wrong guess is never repeated. Keyed by what the user typed (lowercase)."""
    rows = db.scalars(select(ChatAlias).where(ChatAlias.confirmations > ChatAlias.rejections,
                                            ChatAlias.confirmations >= 1)).all()
    return {r.typed.lower(): (r.meant, r.kind) for r in rows}


def run_query(db: Session, user: User | None, p: nl_query.Parsed, pos) -> list:
    """Applies a parsed request with the normal catalog search (so availability/open hours are respected)."""
    max_km = p.max_km if pos else None                    # distance can only be applied if we know where they are
    
    items = cat.search_items(
        db, user, pos, q=" ".join(p.terms) or None, min_price=p.min_price, max_price=p.max_price, spicy=p.spicy, min_rating=p.min_rating,
        max_prep=p.max_prep, max_km=max_km, sort="distance" if (p.sort == "distance" and pos) else
        ("price_asc" if p.sort == "price_asc" else "popular"), limit=60)
    if p.filling:
        items = [i for i in items if "filling" in i.tags]
    if p.vegetarian:
        items = [i for i in items if "vegetarian" in i.tags]
    if p.filling:    # most substantial first: pricier dishes in budget usually mean bigger meals
        items.sort(key=lambda i: -i.price)
    return items


def _line(i) -> str:
    bits = [cedis(i.price), f"from {i.vendor_name}"]
    if i.distance_km is not None:
        bits.append(f"{i.distance_km:.1f} km away")
    bits.append(f"{i.prep_minutes} min prep")
    return f"{i.name}: " + ", ".join(bits)


# ---------------------------------------------------------------- conversation context
# Words that carry no food meaning — used to spot a genuinely new topic ("now pizza")
# versus a follow-up modifier ("what about something spicy?").
_CTX_STOP = STOP | nl_query.FLAGS | {"what", "about", "how", "which", "when", "where", "who", "why", "there",
                            "thing", "things", "option", "options", "one", "ones", "it", "its", "is", "are",
                            "do", "does", "did", "can", "could", "would", "should", "ill", "i'll", "let", "us",
                            "get", "got", "want", "wanna", "instead", "also", "too", "well", "just", "really",
                            "much", "many", "some", "any", "bit", "little", "lot", "very", "still", "even",
                            "back", "again", "still", "right", "okay", "ok", "yes", "yeah", "no", "nope",
                            "sure", "please", "thanks", "thank", "tell", "say", "said", "see", "look", "show",
                            "find", "give", "take", "make", "made", "know", "think", "feel", "seem", "mean",
                            "cheaper", "expensive", "lowest", "highest", "bigger", "smaller", "nearer", "closer",
                            "farther", "further", "earlier", "recommend", "recommended", "suggest", "suggested"}

_CTX_FIELDS = ("max_price", "min_price", "terms", "spicy", "filling", "vegetarian", "max_km", "near_me",
               "min_rating", "max_prep", "sort")


def _parsed_dict(p: nl_query.Parsed | None) -> dict | None:
    if p is None:
        return None
    return {f: getattr(p, f) for f in _CTX_FIELDS}


def _parsed_from_ctx(d: dict | None) -> nl_query.Parsed | None:
    if not d:
        return None
    return nl_query.Parsed(text="", **{k: v for k, v in d.items() if k in _CTX_FIELDS})


def _merge_parsed(prior: nl_query.Parsed, p: nl_query.Parsed) -> nl_query.Parsed:
    """The new message wins wherever it set something; everything else is inherited
    from the conversation so far (budget, distance, dietary prefs, sort)."""
    m = nl_query.Parsed(text=p.text)
    m.max_price = p.max_price if p.max_price is not None else prior.max_price
    m.min_price = p.min_price if p.min_price is not None else prior.min_price
    m.terms = list(p.terms) or list(prior.terms)
    m.spicy = p.spicy if p.spicy is not None else prior.spicy
    m.filling = p.filling or prior.filling
    m.vegetarian = p.vegetarian or prior.vegetarian
    m.max_km = p.max_km if p.max_km is not None else prior.max_km
    m.near_me = p.near_me or prior.near_me
    m.min_rating = p.min_rating if p.min_rating is not None else prior.min_rating
    m.max_prep = p.max_prep if p.max_prep is not None else prior.max_prep
    m.sort = p.sort if p.sort != "popular" else prior.sort
    m.corrections = list(p.corrections)
    return m


def _unknown_food_words(text_lower: str, vocab: set[str]) -> list[str]:
    """Candidate food words for an honest 'we don't have that' search: parser debris
    (numbers, currencies, intent words) is already stripped by content_words."""
    return nl_query.content_words(text_lower)[:5]


def _referential_reply(text_lower: str, prior_items: list[dict]) -> dict | None:
    """Answers that point back at meals already suggested: 'that one', 'the first one',
    'which is cheaper?', 'can I get it delivered?'."""
    if not prior_items:
        return None

    def bits(i):
        extra = ""
        if i.get("distance_km") is not None:
            extra += f", about {i['distance_km']:.1f} km away"
        if i.get("prep_minutes") is not None:
            extra += f", {i['prep_minutes']} min prep"
        return extra

    if re.search(r"\b(deliver\w*|delivery|bring|drop\s*off|come\s+(?:to|over))\b", text_lower):
        i = prior_items[0]
        return {"reply": (f"Yes — {i['name']} from {i['vendor_name']}{bits(i)} can be delivered. "
                          "The delivery fee and exact arrival time are shown at checkout, so you see the full total before paying."),
                "items": [], "filters": [], "parsed": None}

    if re.search(r"\b(cheaper|cheapest|less expensive|lower price|best price|price)\b", text_lower):
        priced = sorted((i for i in prior_items if i.get("price") is not None), key=lambda x: x["price"])
        if len(priced) == 1:
            i = priced[0]
            return {"reply": f"The only option I showed you was {i['name']} at {cedis(i['price'])}. Want me to find cheaper alternatives?",
                    "items": [], "filters": [], "parsed": None}
        if priced:
            lines = "; ".join(f"{i['name']} is {cedis(i['price'])}" for i in priced[:4])
            return {"reply": f"Comparing what I showed you: {lines}. {priced[0]['name']} is the cheapest.",
                    "items": [], "filters": [], "parsed": None}

    m = re.search(r"\b(that one|this one|the first one|first one|the second one|second one|"
                  r"the third one|third one|the other one|the last one)\b", text_lower)
    if m:
        phrase = m.group(1)
        if "last" in phrase:
            i = prior_items[-1]
        elif "second" in phrase:
            i = prior_items[1] if len(prior_items) > 1 else prior_items[0]
        elif "third" in phrase:
            i = prior_items[2] if len(prior_items) > 2 else prior_items[-1]
        elif "other" in phrase:
            i = prior_items[1] if len(prior_items) > 1 else prior_items[0]
        else:
            i = prior_items[0]
        return {"reply": (f"{i['name']} from {i['vendor_name']} — {cedis(i['price'])}{bits(i)}. "
                          "Want me to add it to your cart, or find something similar?"),
                "items": [i], "filters": [], "parsed": None}
    return None


def answer(db: Session, user: User | None, text: str, pos, prior: dict | None = None) -> dict:
    # Check for greetings first
    greeting_response = detect_greeting(text)
    if greeting_response:
        # Add personalized greeting if we know the user
        if user:
            profile = get_user_profile_summary(db, user)
            if "preferences" in profile:
                greeting_response += f" {suggest_based_on_profile(db, user, pos)}"
        return {"reply": greeting_response, "items": [], "filters": [], "parsed": None}

    # Check for conversational follow-ups
    text_lower = text.lower().strip()
    if text_lower in ("yes", "yeah", "yep", "sure", "ok", "okay", "please", "thanks", "thank you"):
        return {"reply": "Great! What would you like to order? You can tell me about your budget, what you're craving, or any dietary preferences. I can also help with meal customizations!", "items": [], "filters": [], "parsed": None}

    if text_lower in ("no", "no thanks", "nope"):
        return {"reply": "No problem! Let me know if you'd like to try a different search or if you have any other questions.", "items": [], "filters": [], "parsed": None}

    # References to what the assistant already showed ("that one", "the first one", "which is cheaper?")
    prior_items = (prior or {}).get("items") or []
    if prior_items:
        ref = _referential_reply(text_lower, prior_items)
        if ref is not None:
            return ref

    # "Show me more"-style follow-ups fall through to a fresh search (excluding what was already shown)
    # instead of the generic profile/help reply below.
    more_followup = bool(prior_items) and bool(re.search(r"\b(more|another|else|different|other)\b", text_lower))
    if re.search(r"\b(show me|more|tell me|what else|anything else)\b", text_lower) and not more_followup:
        if user:
            return {"reply": suggest_based_on_profile(db, user, pos), "items": [], "filters": [], "parsed": None}
        return {"reply": "I'd be happy to help! Try telling me what you're in the mood for, your budget, or any specific dietary needs. For example: \"I want chicken under GH₵50\" or \"spicy vegetarian options\". You can also ask me to customize your meal!", "items": [], "filters": [], "parsed": None}
    
    # Check for profile questions
    if re.search(r"\b(what do you know|my preferences|what have you learned|profile|recommend)\b", text_lower):
        if user:
            profile = get_user_profile_summary(db, user)
            return {"reply": profile["message"], "items": [], "filters": [], "parsed": None}
        return {"reply": "I don't know your preferences yet. Sign in and order some food, and I'll start learning what you like!", "items": [], "filters": [], "parsed": None}
    
    # Check for EXPLICIT ingredient questions (with "what is", "describe", "tell me about")
    # Only answer these if they're clearly asking for information, not searching for food
    if re.search(r"\b(what is|describe|tell me about|explain|definition of)\b", text_lower):
        ingredient_answer = answer_ingredient_question(text, db)
        if ingredient_answer:
            return {"reply": ingredient_answer, "items": [], "filters": [], "parsed": None}
    
    # Check for meal customization requests — only on modification intent words.
    # Bare preference words ("spicy", "mild") are searches, not customizations:
    # "extra spicy"/"less spicy"/"no spice" still match via extra/less/no/without.
    if re.search(r"\b(extra|less|no|without|add|remove|portion|side)\b", text_lower):
        custom = parse_customization(text)
        if any([custom.portion, custom.spice_level, custom.add_ingredients, 
                custom.remove_ingredients, custom.extra_sides, custom.remove_sides]):
            explanation = explain_customization(custom)
            return {"reply": explanation + " I've noted your preferences. Would you like me to find meals that match these, or add this customization to a specific dish?", "items": [], "filters": [], "parsed": None, "customization": custom.to_instruction()}
    
    # PRIMARY: Try to find food matching the request
    # Convert currencies and evaluate math
    processed_text, converted_amount = convert_to_ghs(text)
    processed_text, math_result = evaluate_math(processed_text)
    
    # Parse the processed text
    vocab = _vocab(db)
    aliases = _aliases(db)
    p = nl_query.parse(processed_text, vocab, aliases=aliases)

    # If currency was converted, mention it
    conversion_note = ""
    if converted_amount and p.max_price is None:
        # If we found a currency but it wasn't parsed as budget, try to extract it
        p.max_price = converted_amount
        conversion_note = f" (I converted that to GHS for you)"

    # If the parser didn't understand anything, try original text
    if not p.understood:
        p = nl_query.parse(text, vocab, aliases=aliases)

    # Carry the conversation's context into this turn: follow-ups like "what about something
    # spicy?" or "which is cheaper?" keep the budget/preferences already established.
    prior_parsed = _parsed_from_ctx((prior or {}).get("parsed"))
    if prior_parsed is not None:
        merged = _merge_parsed(prior_parsed, p)
        if not p.terms and not p.understood:
            # A brand-new topic the menu doesn't know ("now pizza") should search honestly
            # rather than silently re-showing the previous results.
            unknown = _unknown_food_words(text_lower, vocab)
            if unknown:
                merged.terms = unknown[:5]
        p = merged

    # Always try to search even if parsing is weak - extract food terms
    if (not p.understood or not p.terms) and prior_parsed is None:
        # Extract any food words from the text as search terms
        food_words = nl_query.content_words(text_lower)
        if food_words:
            p.terms = food_words[:5]
    
    notes = []
    if p.corrections:
        notes.append("I read " + ", ".join(f"'{a}' as '{b}'" for a, b in p.corrections[:3]) +
                     " — did you mean that? Tell me if I got it wrong.")
    if conversion_note:
        notes.append(conversion_note)
    if p.near_me and not pos:
        notes.append("Set your delivery location (top of the home page) so I can find vendors near you.")
    
    items = run_query(db, user, p, pos)
    excluded_shown = False
    if more_followup:
        # "Show me more / another option" -> don't repeat what was already suggested.
        seen = {i.get("id") for i in prior_items}
        kept = [i for i in items if i.id not in seen]
        excluded_shown = len(kept) < len(items)
        items = kept
    filters = p.explain()
    
    # Add time context if user didn't specify a particular food
    time_context = ""
    if not p.terms or len(p.terms) == 0:
        time_context = get_time_context()
        if time_context:
            time_context += " that are suitable for this time of day."
    
    if items:
        top = items[:6]
        reply = f"I found {len(items)} option{'s' if len(items) != 1 else ''}" + (f" (showing the best {len(top)})" if len(items) > len(top) else "") + f"{time_context}. "
        reply += "Best match: " + _line(top[0]) + "."
        reply = enhance_response(reply, top, p.max_price)
        reply += " Would you like me to add any of these to your cart, or would you like to customize one of them?"
        return {"reply": " ".join([reply] + notes), "items": top, "filters": filters, "parsed": p}
    
    # If no items found, provide helpful suggestions
    reply = "I couldn't find anything matching " + (", ".join(filters) or "that") + "."
    if p.max_price is not None:
        relaxed = nl_query.Parsed(**{**p.__dict__, "max_price": None, "min_price": None})
        pricier = run_query(db, user, relaxed, pos)
        if pricier:
            cheapest = min(pricier, key=lambda i: i.price)
            reply += f" The cheapest match without the budget limit is {_line(cheapest)}."
            reply += f" Would you like to increase your budget to {cedis(cheapest.price)}?"
    elif p.max_km is not None and pos:
        farther = run_query(db, user, nl_query.Parsed(**{**p.__dict__, "max_km": None, "near_me": False}), pos)
        if farther:
            reply += f" The nearest match is {_line(min(farther, key=lambda i: i.distance_km or 9999))}."
            reply += " Would you like to expand your search radius?"
    elif excluded_shown:
        reply += " That's everything matching your current preferences — try a bigger budget, a wider area, or different food."
    else:
        # General suggestions when nothing matches
        reply += " Try being more specific, or ask me what's available. For example: \"show me spicy food under GH₵50\" or \"what vegetarian options do you have?\""
    return {"reply": " ".join([reply] + notes), "items": [], "filters": filters, "parsed": p}


# --------------------------------------------------------------------------- conversations + preferences
def _scope_clause(user: User | None, guest_token: str | None):
    """Ownership filter: signed-in users own their conversations; guests own the ones
    carrying their token. Returns None when there is no identity to scope by."""
    if user is not None:
        return AiConversation.user_id == user.id
    if guest_token:
        return and_(AiConversation.guest_token == guest_token, AiConversation.user_id.is_(None))
    return None


def _open_clause(user: User | None, guest_token: str | None):
    clause = _scope_clause(user, guest_token)
    if clause is None:
        return None
    return and_(clause, AiConversation.status.in_(AiConversation.OPEN_STATUSES))


def _owned(db: Session, user: User | None, guest_token: str | None, conversation_id: int) -> AiConversation:
    clause = _scope_clause(user, guest_token)
    if clause is None:
        raise HTTPException(401, {"code": "unauthorized",
                                  "message": "Sign in or start a chat session to manage conversations."})
    conv = db.scalar(select(AiConversation).where(AiConversation.id == conversation_id, clause))
    if conv is None:
        raise HTTPException(404, {"code": "not_found", "message": "Conversation not found."})
    return conv


def _require_open(conv: AiConversation) -> None:
    if conv.status in (AiConversation.CLOSED, AiConversation.EXPIRED):
        raise HTTPException(409, {"code": "conversation_closed",
                                  "message": "This conversation has ended. Start a new one to keep chatting."})


def _active(db: Session, user: User | None, guest_token: str | None) -> AiConversation | None:
    clause = _open_clause(user, guest_token)
    if clause is None:
        return None
    return db.scalar(select(AiConversation).where(clause).order_by(AiConversation.id.desc()).limit(1))


def _messages(db: Session, conv: AiConversation) -> list[dict]:
    rows = db.scalars(select(AiMessage).where(AiMessage.conversation_id == conv.id)
                      .order_by(AiMessage.id)).all()
    return [{"role": m.role, "content": m.content, "item_ids": m.item_ids or [],
             "filters": m.filters or []} for m in rows]


def active_conversation(db: Session, user: User | None, guest_token: str | None) -> dict:
    """The customer's open conversation + history, for restoring the chat after a refresh."""
    conv = _active(db, user, guest_token)
    if conv is None:
        return {"conversation_id": None, "status": None, "messages": []}
    return {"conversation_id": conv.id, "status": conv.status, "messages": _messages(db, conv)}


def close_conversation(db: Session, user: User | None, guest_token: str | None,
                       conversation_id: int | None = None) -> dict:
    if conversation_id:
        conv = _owned(db, user, guest_token, conversation_id)
    else:
        conv = _active(db, user, guest_token)
        if conv is None:
            raise HTTPException(404, {"code": "not_found", "message": "No open conversation."})
    conv.status = AiConversation.CLOSED
    conv.closed_at = utcnow()
    db.commit()
    return {"conversation_id": conv.id, "status": conv.status}


def set_minimised(db: Session, user: User | None, guest_token: str | None,
                  conversation_id: int, minimised: bool) -> dict:
    conv = _owned(db, user, guest_token, conversation_id)
    _require_open(conv)
    conv.status = AiConversation.MINIMISED if minimised else AiConversation.ACTIVE
    db.commit()
    return {"conversation_id": conv.id, "status": conv.status}


def expire_stale(db: Session, days: int = 30) -> int:
    """Session-expiration policy: conversations idle for `days` are EXPIRED, not deleted —
    history is preserved but they can no longer accept messages."""
    cutoff = utcnow() - timedelta(days=days)
    res = db.execute(update(AiConversation)
                     .where(AiConversation.status.in_(AiConversation.OPEN_STATUSES),
                            or_(AiConversation.last_activity_at < cutoff,
                                and_(AiConversation.last_activity_at.is_(None),
                                     AiConversation.created_at < cutoff)))
                     .values(status=AiConversation.EXPIRED))
    db.commit()
    return res.rowcount or 0


def _jsonable(o):
    """model_dump() leaves Decimal/datetime values that the JSON context column can't store."""
    if isinstance(o, Decimal):
        return float(o)
    if isinstance(o, datetime):
        return o.isoformat()
    if isinstance(o, dict):
        return {k: _jsonable(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_jsonable(v) for v in o]
    return o


def _dump_items(items: list) -> list:
    return [_jsonable(i.model_dump() if hasattr(i, "model_dump") else i) for i in items]


_NEGATION = re.compile(r"\b(wrong|didn'?t mean|did not mean|not what i meant|that'?s not|no i meant|"
                       r"actually i meant|incorrect|you misunderstood)\b")
_AFFIRM = re.compile(r"^\s*(yes|yeah|yep|yup|ok|okay|sure|show me( more)?|the first one|that one|"
                     r"add it|more|perfect|great|correct|exactly)\b")


def _alias_row(db: Session, typed: str, meant: str, kind: str) -> ChatAlias:
    row = db.scalar(select(ChatAlias).where(ChatAlias.typed == typed, ChatAlias.meant == meant,
                                          ChatAlias.kind == kind))
    if row is None:
        row = ChatAlias(typed=typed, meant=meant, kind=kind, shown=0, confirmations=0, rejections=0)
        db.add(row)
    return row


def _resolve_pending_corrections(db: Session, prior_ctx: dict | None, text: str) -> None:
    """The user's reply to a 'did you mean' correction is the training signal:
    explicit negation -> rejection; repeating the corrected word or a short affirmative -> confirmation.
    Anything else resolves nothing — we never guess that silence means agreement."""
    pending = (prior_ctx or {}).get("pending_corrections") or []
    if not pending:
        return
    t = text.lower().strip()
    stems = {nl_query.stem(w) for w in re.findall(r"[a-z]+", t)}
    rejected = bool(_NEGATION.search(t))
    affirmed = bool(_AFFIRM.match(t))
    for typed, meant in pending[:5]:
        kind = "flag" if meant in nl_query.FLAG_WORDS or nl_query.FLAG_WORDS.get(meant) else "menu"
        row = _alias_row(db, typed, meant, kind)
        if rejected:
            row.rejections += 1
        elif affirmed or nl_query.stem(meant.split()[0]) in stems:
            row.confirmations += 1
        row.last_seen_at = utcnow()


def _record_corrections_shown(db: Session, p: nl_query.Parsed | None) -> None:
    for typed, meant in (p.corrections if p else []):
        kind = "flag" if meant in nl_query.FLAG_WORDS or nl_query.FLAG_WORDS.get(meant) else "menu"
        row = _alias_row(db, typed.lower(), meant, kind)
        row.shown += 1
        row.last_seen_at = utcnow()


def _item_id(i) -> int | None:
    return i.get("id") if isinstance(i, dict) else getattr(i, "id", None)


def chat(db: Session, user: User | None, text: str, pos, conversation_id: int | None,
         guest_token: str | None = None) -> dict:
    # Resolve (or create) the conversation BEFORE answering so follow-ups see its context.
    conv = None
    if conversation_id:
        conv = _owned(db, user, guest_token, conversation_id)
        _require_open(conv)
        if conv.status == AiConversation.MINIMISED:
            conv.status = AiConversation.ACTIVE          # sending a message resumes it
    elif user is not None or guest_token:
        # Reuse the open conversation instead of always creating one — double-clicks and
        # retried requests must not spawn parallel conversations.
        conv = _active(db, user, guest_token)
        if conv is not None:
            if conv.status == AiConversation.MINIMISED:
                conv.status = AiConversation.ACTIVE
        else:
            conv = AiConversation(user_id=user.id if user else None,
                                  guest_token=None if user else guest_token,
                                  title=text[:80], status=AiConversation.ACTIVE,
                                  last_activity_at=utcnow())
            db.add(conv)
            try:
                db.flush()
            except IntegrityError:                        # lost a create race — reuse the winner
                db.rollback()
                conv = _active(db, user, guest_token)
                if conv is None:
                    raise

    prior = (conv.context or {}) if conv else None
    if conv is not None:
        _resolve_pending_corrections(db, prior, text)
    result = answer(db, user, text, pos, prior=prior)

    if conv is not None:
        db.add(AiMessage(conversation_id=conv.id, role="user", content=text))
        db.add(AiMessage(conversation_id=conv.id, role="assistant", content=result["reply"],
                         item_ids=[i for i in (_item_id(x) for x in result["items"]) if i],
                         filters=result["filters"]))
        if result["parsed"] is not None:
            conv.context = {"parsed": _parsed_dict(result["parsed"]),
                            "items": _dump_items(result["items"]) or (conv.context or {}).get("items") or [],
                            "pending_corrections": [[t, m] for t, m in result["parsed"].corrections[:5]]}
            _record_corrections_shown(db, result["parsed"])
        conv.last_activity_at = utcnow()
        if user is not None:
            learn(db, user, result["parsed"])
        db.commit()
    return {"conversation_id": conv.id if conv else None, "reply": result["reply"],
            "items": _dump_items(result["items"]), "filters": result["filters"]}


def learn(db: Session, user: User, p: nl_query.Parsed | None) -> None:
    if p is None:
        return
    pref = db.get(CustomerPreference, user.id) or CustomerPreference(user_id=user.id, budget_samples=0)
    db.add(pref)
    if p.spicy is not None:
        pref.spicy_preference = p.spicy
    if p.max_price is not None:
        n = pref.budget_samples or 0
        pref.avg_budget = ((pref.avg_budget or 0) * n + p.max_price) / (n + 1)
        pref.budget_samples = n + 1


def history(db: Session, user: User | None, conversation_id: int,
            guest_token: str | None = None) -> list[dict]:
    conv = _owned(db, user, guest_token, conversation_id)
    return _messages(db, conv)


@order_events.subscribe
def learn_from_delivery(db, order, old, new, actor_role, background):
    """When an order is delivered, remember which categories this customer actually orders."""
    done = (OrderStatus.DELIVERED, OrderStatus.COLLECTED)
    if new not in done or old in done:
        return
    rows = db.execute(select(Category.name, func.count()).join(MenuItem, MenuItem.category_id == Category.id)
                      .join(Order, Order.customer_id == order.customer_id)
                      .where(Order.status.in_(done), MenuItem.vendor_id == Order.vendor_id)
                      .group_by(Category.name).order_by(func.count().desc()).limit(3)).all()
    pref = db.get(CustomerPreference, order.customer_id) or CustomerPreference(user_id=order.customer_id, budget_samples=0)
    db.add(pref)
    pref.top_categories = [r[0] for r in rows]
