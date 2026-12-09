"""Natural-language -> search filters. Pure functions, no database writes, no model calls.

Rule-based on purpose: a language model could invent vendors/prices. This parser only EXTRACTS
constraints from the words ("under GH₵50", "spicy", "within 3 km"); the answer then comes from
real database rows. Food words are matched against a vocabulary built from the live menu.
"""
import difflib
import re
from dataclasses import dataclass, field

from app.core.money import cedis_compact

STOP = {"and", "the", "with", "for", "want", "need", "get", "give", "show", "something", "some", "any", "food", "meal", "meals",
        "eat", "eating", "have", "can", "you", "please", "near", "nearby", "under", "below", "than", "less", "from",
        "that", "this", "now", "today", "me", "my", "i", "im", "ghs", "cedis", "cedi", "like", "good", "best", "find", "order", "plate",
        "hi", "hello", "hey", "how", "are", "doing", "up", "whats", "what's", "morning", "afternoon", "evening", "greetings",
        # intent/filler words that are never food searches
        "between", "to", "until", "till", "at", "least", "minimum", "maximum", "max", "min", "only", "got", "around", "about",
        "approximately", "approx", "kind", "sort", "of", "a", "an", "or", "per", "each", "every", "much", "many", "lot", "lots",
        "chop", "chopping", "chopbar", "linking", "supper", "brunch", "dinner", "lunch", "breakfast", "snack", "snacks"}
# words that become filters, never search terms
FLAGS = {"spicy", "hot", "pepper", "filling", "hearty", "heavy", "cheap", "cheapest", "affordable", "quick", "fast", "mild",
         "vegetarian", "veggie", "budget", "budgets", "buget", "bugets", "budjet", "budjets", "budghet", "budghets", "bidget", "bidgets"}
# quality words: the customer wants "nice/good" food -> we surface well-rated vendors, not keyword matches
QUALITY = {"nice", "good", "great", "tasty", "delicious", "delicius", "yummy", "quality", "proper", "sweet", "best",
           "lovely", "amazing", "decent", "fingerlicking"}
# phrases that mean "cheap" without using the word
CHEAP_PHRASES = re.compile(
    r"\b(not much money|short on (?:cash|money)|on a budget|tight budget|small budget|pocket friendly|"
    r"easy on the pocket|won't cost much|wont cost much|doesn't cost much|doesnt cost much|"
    r"no money|little money|small money|broke|student friendly|cheap meal|cheap food|budget meal|budget food|"
    r"have much money|hav much mon|tight on cash|cash is tight|money is tight|no cash|short change)\b")
NUM = r"(\d+(?:\.\d+)?)(?!\.?\d)"   # never match part of a longer number (20 -> 2)
CUR = r"(?:ghs|gh₵|gh¢|₵|cedis?|gh(?![a-z])|\$|€|£|usd|eur|gbp|dollar|euro|pound)"


def stem(w: str) -> str:
    w = w.lower()
    for suf in ("ies", "es", "s"):
        if len(w) > 4 and w.endswith(suf):
            return w[: -len(suf)] + ("y" if suf == "ies" else "")
    return w


@dataclass
class Parsed:
    text: str
    max_price: float | None = None
    min_price: float | None = None
    terms: list[str] = field(default_factory=list)
    spicy: bool | None = None
    filling: bool = False
    vegetarian: bool = False
    max_km: float | None = None
    near_me: bool = False
    min_rating: float | None = None
    max_prep: int | None = None
    sort: str = "popular"
    corrections: list[tuple[str, str]] = field(default_factory=list)   # (what they typed, what we read it as)

    def explain(self) -> list[str]:
        """Human-readable list of what was understood (shown to the user so nothing is hidden)."""
        out = []
        if self.terms:
            out.append("Looking for: " + ", ".join(self.terms))
        if self.min_price is not None and self.max_price is not None:
            out.append(f"Budget: {cedis_compact(self.min_price)} – {cedis_compact(self.max_price)}")
        elif self.min_price is not None:
            out.append(f"Budget: from {cedis_compact(self.min_price)}")
        elif self.max_price is not None:
            out.append(f"Budget: up to {cedis_compact(self.max_price)}")
        if self.spicy is True:
            out.append("Spicy")
        if self.spicy is False:
            out.append("Not spicy")
        if self.filling:
            out.append("Filling")
        if self.vegetarian:
            out.append("Vegetarian")
        if self.max_km is not None:
            out.append(f"Within {self.max_km:g} km")
        if self.min_rating is not None:
            out.append(f"Rated {self.min_rating:g}+ stars")
        if self.max_prep is not None:
            out.append(f"Ready in {self.max_prep} min or less")
        if self.sort == "price_asc":
            out.append("Cheapest first")
        for typed, meant in self.corrections:
            out.append(f"Read '{typed}' as '{meant}'")
        return out

    @property
    def understood(self) -> bool:
        return bool(self.explain())


def build_vocab(rows: list[tuple[str, str]]) -> set[str]:
    """rows = [(item name or category name, tags)] -> set of stemmed food words in the live menu."""
    vocab: set[str] = set()
    for name, tags in rows:
        for w in re.findall(r"[a-zA-Z]+", f"{name} {tags or ''}"):
            if len(w) >= 3 and w.lower() not in STOP and w.lower() not in FLAGS and w.lower() not in QUALITY:
                vocab.add(stem(w))
    return vocab


def _ranges(t: str) -> tuple[str, list[tuple[float, float]]]:
    """Find "between X and Y" / "from X to Y" / "X-Y cedis" price ranges; returns (masked_text, ranges).
    Matched spans are blanked so the single-price patterns can't re-read half a range."""
    pats = [
        r"between\s+(?:" + CUR + r"\s*)?" + NUM + r"(?:\s*" + CUR + r")?\s+and\s+(?:" + CUR + r"\s*)?" + NUM,
        r"from\s+(?:" + CUR + r"\s*)?" + NUM + r"\s+to\s+(?:" + CUR + r"\s*)?" + NUM,
        CUR + r"\s*" + NUM + r"\s*(?:-|–|—|to)\s*" + NUM,
        NUM + r"\s*" + CUR + r"\s*(?:-|–|—)\s*" + NUM,
        NUM + r"\s*(?:-|–|—)\s*" + NUM + r"\s*" + CUR,
        NUM + r"\s*" + CUR + r"\s+and\s+" + NUM + r"\s*" + CUR,      # "1gh and 20gh"
        NUM + r"\s*" + CUR + r"\s+(?:to|and|until|till)\s+" + NUM + r"\s*" + CUR,   # "1gh to 20gh"
        CUR + r"\s*" + NUM + r"\s+(?:to|and|until|till)\s+" + NUM + r"\s*" + CUR,   # "gh₵1 to gh₵20"
    ]
    found: list[tuple[float, float, int, int]] = []
    for pat in pats:
        for m in re.finditer(pat, t):
            nums = [float(x) for x in re.findall(NUM, m.group(0))]
            if len(nums) >= 2:
                found.append((min(nums[:2]), max(nums[:2]), m.start(), m.end()))
    masked = t
    for lo, hi, s, e in sorted(found, key=lambda x: -x[2]):     # mask right-to-left
        masked = masked[:s] + " " * (e - s) + masked[e:]
    # de-duplicate overlapping ranges (same span can match two patterns)
    spans = sorted({(s, e) for _, _, s, e in found})
    ranges = []
    for lo, hi, s, e in found:
        if (s, e) in spans:
            ranges.append((lo, hi))
            spans.remove((s, e))
    return masked, ranges[:1] if ranges else []


# canonical flag words -> what they set, for typo-tolerant intent matching
FLAG_WORDS = {"spicy": "spicy", "hot": "spicy", "pepper": "spicy", "peppery": "spicy", "fiery": "spicy",
              "mild": "mild", "filling": "filling", "hearty": "filling", "heavy": "filling",
              "cheap": "cheap", "cheapest": "cheap", "affordable": "cheap", "inexpensive": "cheap",
              "quick": "quick", "fast": "quick", "vegetarian": "veg", "veggie": "veg", "vegan": "veg", "vegitrian": "veg"}


def _fuzzy(word: str, choices, cutoff: float = 0.78, min_len: int = 5) -> str | None:
    """Closest match for a misspelled word, or None. Short words are too risky to guess."""
    if len(word) < min_len:
        return None
    m = difflib.get_close_matches(word, list(choices), n=1, cutoff=cutoff)
    return m[0] if m else None


def _flag_fuzzy(w: str) -> str | None:
    """Typo-tolerant match against flag vocabulary; returns the matched KEY.
    4-letter words allowed at a stricter cutoff (e.g. 'spcy' -> 'spicy')."""
    return _fuzzy(w, FLAG_WORDS.keys(), cutoff=0.82, min_len=4)


def content_words(text: str) -> list[str]:
    """Tokens that could plausibly be food searches: strips digits, currencies, units,
    flags, quality words and every known intent/filler word. Used for honest fallback term
    extraction — never invents terms and never keeps parser debris like "between" or "buget"."""
    t = text.lower()
    t = re.sub(NUM, " ", t)
    t = re.sub(CUR, " ", t)
    t = re.sub(r"\b(?:km|kms|kilomet(?:er|re)s?|mins?|minutes?|hours?|stars?|star|cedis?|ghs?|gh₵|₵|\$|€|£)\b", " ", t)
    out = []
    for w in re.findall(r"[a-z]+", t):
        if len(w) < 3 or w in STOP or w in FLAGS or w in QUALITY:
            continue
        s = stem(w)
        if s not in out:
            out.append(s)
    return out


def parse(text: str, vocab: set[str] | None = None,
          aliases: dict[str, tuple[str, str]] | None = None) -> Parsed:
    t = text.lower().replace("’", "'")
    p = Parsed(text=text)

    # ---- price ranges first ("between GH₵1 and GH₵20"), then mask them out of later passes
    masked, ranges = _ranges(t)
    t_eval = masked
    if ranges:
        p.min_price, p.max_price = ranges[0]

    # ---- distance first, so "within 3 km" is never mistaken for a budget
    if m := re.search(NUM + r"\s*(?:km|kms|kilomet(?:er|re)s?)\b", t_eval):
        p.max_km = float(m.group(1))
    if re.search(r"\b(near me|nearby|close by|closest|nearest|around me|near here)\b", t_eval):
        p.near_me = True
        p.max_km = p.max_km or 5.0
        p.sort = "distance"

    # ---- budget: evaluate simple math, then read money mentions
    math_pattern = r"(\d+(?:\.\d+)?)\s*([\+\-\*\/])\s*(\d+(?:\.\d+)?)"
    for match in re.finditer(math_pattern, t_eval):
        num1, op, num2 = float(match.group(1)), match.group(2), float(match.group(3))
        result = {"+": num1 + num2, "-": num1 - num2, "*": num1 * num2, "/": num1 / num2 if num2 else 0}.get(op)
        if result is not None:
            t_eval = t_eval[:match.start()] + f"{result:.2f}" + t_eval[match.end():]

    money = list(re.finditer(CUR + r"\s*" + NUM + "|" + NUM + r"\s*" + CUR, t_eval))
    amounts = []
    for m in money:
        g = m.group(1) or m.group(2)
        if g:
            amounts.append(float(g))

    # "from/above/over/more than/minimum X" -> floor; "under/below/up to/budget/have X" -> ceiling.
    # "with/for" deliberately NOT triggers: "order for 2" is not a GH₵2 budget.
    floor_pat = re.compile(r"\b(?:at least|minimum|min|from|above|over|more than|greater than|starting at)"
                           r"(?:\s+(?:of|is|at|:|=))?\s*(?:" + CUR + r"\s*)?" + NUM)
    ceil_pat = re.compile(r"\b(?:under|below|less than|max(?:imum)?|up to|budget(?:s|ed)?|bugets?|budjets?|budghets?|bidgets?|"
                          r"only|have|has|spend(?:ing)?|within|around|about)"
                          r"(?:\s+(?:of|is|at|:|=))?\s*(?:" + CUR + r"\s*)?" + NUM +
                          r"(?!\s*(?:km|kms|kilomet|min|mins|minute|star|ghs?|cedis?|gh₵|₵|\$|€|£|usd|eur|gbp|dollars?|euros?|pounds?))")
    if p.min_price is None and (m := floor_pat.search(t_eval)):
        p.min_price = float(m.group(1))
    if p.max_price is None and (m := ceil_pat.search(t_eval)):
        p.max_price = float(m.group(1))
    if p.max_price is None and p.min_price is None and len(amounts) == 1:
        p.max_price = amounts[0]                            # a lone "GH₵40" reads as a budget cap
    if p.max_price is None and p.min_price is None and len(amounts) >= 2 and \
            re.search(r"\b(between|from|to)\b|[-–—]", t_eval):
        p.min_price, p.max_price = min(amounts), max(amounts)

    # ---- rating
    if m := re.search(NUM + r"\s*\+?\s*(?:stars?|star rating)", t_eval):
        p.min_rating = min(5.0, float(m.group(1)))
    elif re.search(r"\b(top rated|best rated|highly rated|well reviewed|good reviews)\b", t_eval):
        p.min_rating = 4.3

    # ---- preparation time
    if m := re.search(r"\b(?:under|within|less than|in)\s*" + NUM + r"\s*(?:min|mins|minutes?)\b", t_eval):
        p.max_prep = int(float(m.group(1)))
    elif re.search(r"\b(quick|fast|hurry|asap|urgent)\b", t_eval):
        p.max_prep = 15

    # ---- flags & quality (exact first, then typo-tolerant)
    tokens = re.findall(r"[a-z]+", t_eval)
    flagged = set()
    for w in tokens:
        if w in FLAG_WORDS:
            flagged.add(FLAG_WORDS[w])
            continue
        al = (aliases or {}).get(w) or (aliases or {}).get(stem(w))
        if al and al[1] == "flag":
            meant = al[0]
            flagged.add(FLAG_WORDS.get(meant, meant))
            p.corrections.append((w, meant))
            continue
        fm = _flag_fuzzy(stem(w)) or _flag_fuzzy(w)
        if fm:
            flagged.add(FLAG_WORDS[fm])
            p.corrections.append((w, fm))
    if "mild" in flagged or re.search(r"\b(not spicy|no pepper|without pepper|no spice|non-spicy)\b", t_eval):
        p.spicy = False
    elif "spicy" in flagged:
        p.spicy = True
    p.filling = "filling" in flagged or bool(re.search(r"\b(big portion|full up|very hungry|starving|chop well)\b", t_eval))
    p.vegetarian = "veg" in flagged
    if "cheap" in flagged or CHEAP_PHRASES.search(t_eval):
        p.sort = "price_asc"
    if "quick" in flagged and p.max_prep is None:
        p.max_prep = 15
    # "something nice / good food" -> surface well-rated vendors (we never invent a rating ourselves)
    if p.min_rating is None and re.search(r"\b(" + "|".join(sorted(QUALITY, key=len, reverse=True)) + r")\b", t_eval):
        p.min_rating = 4.0

    # ---- food words: exact menu-vocab match first, then fuzzy "did you mean" correction
    if vocab:
        seen: list[str] = []
        for w in re.findall(r"[a-z]+", t_eval):
            if len(w) < 3 or w in STOP or w in FLAGS or w in QUALITY:
                continue
            s = stem(w)
            hit = s if s in vocab else None
            if hit is None:
                al = (aliases or {}).get(w) or (aliases or {}).get(s)
                if al and al[1] == "menu" and al[0] in vocab:
                    hit = al[0]
                    p.corrections.append((w, hit))
            if hit is None:
                hit = _fuzzy(s, vocab, cutoff=0.72) or (s != w and _fuzzy(w, vocab, cutoff=0.72))
                if hit:
                    p.corrections.append((w, hit))
            if hit and hit not in seen:
                seen.append(hit)
        p.terms = seen
    p.corrections = list(dict.fromkeys(p.corrections))
    return p
