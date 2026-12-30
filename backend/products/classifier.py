"""
Core halal classification engine.

Takes a product's raw ingredient text (and optionally its brand) and returns
a verdict of HALAL, HARAM, or DOUBTFUL with full reasoning.

This module has no dependency on views, serializers, or request objects —
it is plain, testable Python that the API layer calls.
"""

import re
import unicodedata
from dataclasses import dataclass, field
from enum import Enum
from functools import lru_cache

from products.models import Certification, Ingredient


class Verdict(str, Enum):
    HALAL = "halal"
    HARAM = "haram"
    DOUBTFUL = "doubtful"


@dataclass
class TriggeredIngredient:
    name: str
    reason: str
    matched: bool = True  # False = ingredient not found in our DB ("not yet classified")


@dataclass
class ClassificationResult:
    verdict: Verdict
    # HARAM: single-element list (the first haram ingredient found)
    # DOUBTFUL: all triggering ingredients, including unrecognised ones
    # HALAL: empty
    triggers: list[TriggeredIngredient] = field(default_factory=list)
    certifying_body: str | None = None  # set when a certification overrides Doubtful → Halal


# ---------------------------------------------------------------------------
# Ingredient text parser
# ---------------------------------------------------------------------------

_STRIP_LABEL: re.Pattern[str] = re.compile(r"^ingredients\s*:\s*", re.IGNORECASE)

_INCOMPLETE_LABEL_REASON: str = (
    "Our data lists only one ingredient for this product, and the product isn't named after it. "
    "Other ingredients may be missing, so please check the label on the package."
)

# Every kind of bracket separates ingredients, and so do commas and semicolons.
# The exception is a comma inside a number, because "1,5%" is one amount.
_SEPARATORS: re.Pattern[str] = re.compile(r"[()\[\]{};]|,(?!(?<=\d,)\d)")

_PERCENTAGE: re.Pattern[str] = re.compile(r"\d+(?:[.,]\d+)?\s*%")

# "E 471", "E-471" and "E471" are all the same additive.
_E_NUMBER: re.Pattern[str] = re.compile(r"\be[\s-]?(\d{3,4})(?!\d)")

# One word is an E-number, a run of letters or a run of digits. Splitting letters
# from digits means "pork10" still contains the word "pork".
_WORD: re.Pattern[str] = re.compile(r"e\d{3,4}(?![^\W_])|[^\W\d_]+|\d+")

_UNCLASSIFIED_REASON = (
    "Ingredient not yet classified in our database — "
    "verify independently with the manufacturer or a certifying body."
)


@lru_cache(maxsize=8192)
def _to_words(text: str) -> tuple[str, ...]:
    """
    Turn text into simple lower-case words, so that two spellings can be compared.

    Accents, punctuation and percentages are removed. The result is remembered,
    because the same ingredient names are compared again for every product.

    Parameters:
        text: Any ingredient text, such as "Huile _végétale_ 5%".

    Returns:
        The words in order, such as ("huile", "vegetale"). Empty if there are none.
    """
    # NFKD separates a letter from its accent, so the accent can then be dropped.
    decomposed: str = unicodedata.normalize("NFKD", text.casefold())
    plain: str = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    plain = plain.replace("œ", "oe")
    plain = _PERCENTAGE.sub(" ", plain)
    plain = _E_NUMBER.sub(r"e\1", plain)
    words: list[str] = _WORD.findall(plain)
    return tuple(words)


def parse_ingredients(text: str) -> list[str]:
    """
    Split the ingredient text from a label into single ingredients.

    Ingredients inside brackets are listed next to the one they belong to, so each
    can be checked separately. Brackets are never counted or paired up: many labels
    in our data have one missing, and no ingredient may be lost because of that.

    Parameters:
        text: The raw ingredient text from Open Food Facts.

    Returns:
        The ingredients in label order. Pieces with no words, such as "5%", are left out.

    Example:
        parse_ingredients("Enriched Flour (Wheat Flour, Iron), Sugar")
        returns ["Enriched Flour", "Wheat Flour", "Iron", "Sugar"]
    """
    without_label: str = _STRIP_LABEL.sub("", text.strip())
    pieces: list[str] = [piece.strip(" .\t\r\n") for piece in _SEPARATORS.split(without_label)]
    ingredients: list[str] = [piece for piece in pieces if _to_words(piece)]
    return ingredients


# ---------------------------------------------------------------------------
# Token → Ingredient matching
# ---------------------------------------------------------------------------

_SEVERITY: dict[str, int] = {
    Ingredient.Category.HARAM: 3,
    Ingredient.Category.DOUBTFUL: 2,
    Ingredient.Category.HALAL: 1,
}


# These words say how an ingredient was grown, not what it is, so "organic sugar"
# can be treated as sugar.
_ORGANIC_WORDS: frozenset[str] = frozenset(
    {
        "organic",
        "bio",
        "biologique",
        "biologiques",
        "biologico",
        "biologica",
        "biologisch",
        "biologische",
        "ecologico",
        "ecologica",
    }
)


@dataclass(frozen=True)
class _TermMatch:
    """One place where an ingredient's name or alias was found inside a token."""

    start: int  # position of the first matching word
    end: int  # position just after the last matching word
    ingredient: Ingredient

    @property
    def length(self) -> int:
        """
        Count how many words were matched. More words means a more precise match.

        Returns:
            The number of words.
        """
        return self.end - self.start


def _find_term(term: str, words: tuple[str, ...]) -> list[tuple[int, int]]:
    """
    Find every place where a term appears in a list of words.

    Only whole words count, so "rum" is not found in "durum". The last word may have
    a plural "s". A term ending in "*" also matches longer words that start with it,
    because German and Dutch join words: "schwein*" is found in "schweinegelatine".

    Parameters:
        term: An ingredient name, E-number or alias, such as "red wine".
        words: The words to search, as returned by _to_words().

    Returns:
        The start and end position of each match. Empty if the term isn't there.
    """
    term_words: tuple[str, ...] = _to_words(term)
    if not term_words:
        return []

    first_words: tuple[str, ...] = term_words[:-1]
    last_word: str = term_words[-1]
    is_prefix: bool = term.endswith("*")
    size: int = len(term_words)
    found: list[tuple[int, int]] = []

    for start in range(len(words) - size + 1):
        end: int = start + size
        candidate: str = words[end - 1]
        last_word_matches: bool = (
            candidate in (last_word, last_word + "s")
            or is_prefix
            and candidate.startswith(last_word)
        )
        if last_word_matches and words[start : end - 1] == first_words:
            found.append((start, end))

    return found


def _best_match(token: str, all_ingredients: list[Ingredient]) -> Ingredient | None:
    """
    Find the ingredient in our database that best describes one label ingredient.

    How it decides:
      1. Find every name, E-number and alias that appears as whole words.
      2. Drop a match that sits inside a longer one. In "red wine vinegar", "red wine
         vinegar" replaces "wine".
      3. Drop a Halal match unless it covers the whole token. "Water with chicken fat"
         contains water, but that doesn't make it Halal.
      4. Of what is left, take the strictest category, then the longest match.

    Parameters:
        token: One ingredient from the label.
        all_ingredients: Every ingredient in our database.

    Returns:
        The best matching ingredient, or None if we don't know this one.
    """
    words: tuple[str, ...] = _to_words(token)

    matches: list[_TermMatch] = []
    for ingredient in all_ingredients:
        terms: list[str] = [ingredient.name, ingredient.e_number, *(ingredient.aliases or [])]
        for term in terms:
            for start, end in _find_term(term, words):
                matches.append(_TermMatch(start, end, ingredient))

    def is_replaced(match: _TermMatch) -> bool:
        """
        Check whether a longer match covers the same words as this one.

        Parameters:
            match: The match to check against all the others.

        Returns:
            True if a longer match contains it.
        """
        return any(
            other.start <= match.start and match.end <= other.end and other.length > match.length
            for other in matches
        )

    def is_allowed(match: _TermMatch) -> bool:
        """
        Check the rule that a Halal match has to cover the whole token.

        Parameters:
            match: The match to check.

        Returns:
            True for any Haram or Doubtful match, and for a Halal one that leaves no
            other words over apart from words like "organic".
        """
        left_over: tuple[str, ...] = words[: match.start] + words[match.end :]
        return match.ingredient.category != Ingredient.Category.HALAL or all(
            word in _ORGANIC_WORDS for word in left_over
        )

    # Step 2 has to look at every match, including Halal ones that step 3 drops. That
    # is how "blood orange flavor" avoids being Haram without becoming Halal.
    remaining: list[_TermMatch] = [m for m in matches if not is_replaced(m) and is_allowed(m)]
    if not remaining:
        return None

    best: _TermMatch = max(
        remaining, key=lambda m: (_SEVERITY.get(m.ingredient.category, 0), m.length)
    )
    return best.ingredient


# ---------------------------------------------------------------------------
# Main classification function
# ---------------------------------------------------------------------------


def classify_ingredient(token: str, all_ingredients: list[Ingredient]) -> ClassificationResult:
    """
    Classify one single ingredient, such as "red wine" or "sugar".

    This is a small version of classify(), which calls it once for every
    ingredient on the label. It knows nothing about brands or certifications.

    Parameters:
        token: One ingredient from the label, as returned by parse_ingredients().
        all_ingredients: Every ingredient in our database.

    Returns:
        HARAM or DOUBTFUL with the one ingredient that caused it, or HALAL with
        no triggers. An ingredient we don't know is always DOUBTFUL.

    Example:
        classify_ingredient("durum wheat", list(Ingredient.objects.all())).verdict
    """
    match: Ingredient | None = _best_match(token, all_ingredients)

    if match is None:
        # Unknown could mean Haram, so the safe answer is Doubtful and never Halal.
        unknown: TriggeredIngredient = TriggeredIngredient(
            name=token, reason=_UNCLASSIFIED_REASON, matched=False
        )
        return ClassificationResult(verdict=Verdict.DOUBTFUL, triggers=[unknown])

    if match.category == Ingredient.Category.HALAL:
        return ClassificationResult(verdict=Verdict.HALAL)

    verdict: Verdict = (
        Verdict.HARAM if match.category == Ingredient.Category.HARAM else Verdict.DOUBTFUL
    )
    trigger: TriggeredIngredient = TriggeredIngredient(name=match.name, reason=match.reason)
    return ClassificationResult(verdict=verdict, triggers=[trigger])


def _looks_incomplete(
    tokens: list[str], product_name: str, all_ingredients: list[Ingredient]
) -> bool:
    """
    Check whether a label seems to be missing ingredients.

    Some products in our data list a single ingredient although they contain more. One
    gummy candy lists only "glucose syrup" and leaves out the gelatin. One ingredient is
    normal for a bag of sugar, so it is accepted when the product is named after it.

    Parameters:
        tokens: The ingredients from the label, as returned by parse_ingredients().
        product_name: The product's name. If it is empty, one ingredient isn't enough.
        all_ingredients: Every ingredient in our database.

    Returns:
        True if there is only one ingredient and the product's name doesn't mention it.
    """
    # Comparing words means "Sugar, SUGAR" counts as one ingredient.
    different: set[tuple[str, ...]] = {_to_words(token) for token in tokens}
    if len(different) != 1:
        return False

    ingredient: Ingredient | None = _best_match(tokens[0], all_ingredients)
    if ingredient is None:
        return True

    # Checking every alias lets a French name match an English label.
    name_words: tuple[str, ...] = _to_words(product_name)
    terms: list[str] = [ingredient.name, *(ingredient.aliases or [])]
    return not any(_find_term(term, name_words) for term in terms)


def classify(
    ingredients_text: str, brand: str = "", product_name: str = ""
) -> ClassificationResult:
    """
    Classify a product as HALAL, HARAM, or DOUBTFUL.

    Parameters:
        ingredients_text: The raw ingredient text from the product's label.
        brand: The product's brand, used to look for a certification. May be empty.
        product_name: The product's name, used to spot a label with missing ingredients.
            Without it, a label with a single ingredient is never Halal.

    Returns:
        The verdict, the ingredients that caused it, and the certifying body if a
        certification made the product Halal.

    Algorithm (docs/spec.md §3):
      1. Parse raw ingredient text into tokens.
      2. Match each token against the Ingredient table (name + aliases).
      3. First HARAM match → return HARAM immediately (short-circuit).
      4. Collect DOUBTFUL matches + unrecognised tokens as candidates.
         Unrecognised = safe failure mode is DOUBTFUL, never HALAL.
      5. Any unrecognised token → DOUBTFUL, even if the brand is certified.
      6. Only one ingredient, and the product isn't named after it → DOUBTFUL, even if
         the brand is certified, because the label data is probably incomplete.
      7. If brand has an active Certification → HALAL (overrides DOUBTFUL matches).
      8. No candidates → HALAL.
      9. Candidates present, no cert → DOUBTFUL.
    """
    tokens: list[str] = parse_ingredients(ingredients_text)

    # No tokens means no ingredient data at all (empty string, whitespace, or
    # a label-only string like "INGREDIENTS:"). Per docs/spec.md §3 the safe
    # failure mode is DOUBTFUL — never assume Halal due to missing data.
    if not tokens:
        return ClassificationResult(
            verdict=Verdict.DOUBTFUL,
            triggers=[
                TriggeredIngredient(
                    name="No ingredient data",
                    reason=(
                        "Ingredient information is not available for this product. "
                        "Please verify independently with the manufacturer or a certifying body."
                    ),
                    matched=False,
                )
            ],
        )

    # Load all ingredients once — table is small enough to fit in memory.
    all_ingredients: list[Ingredient] = list(Ingredient.objects.all())

    doubtful_candidates: list[TriggeredIngredient] = []
    seen_names: set[str] = set()  # deduplicate repeated ingredients

    for token in tokens:
        result: ClassificationResult = classify_ingredient(token, all_ingredients)

        # One Haram ingredient decides the whole product, so there is no need to go on.
        if result.verdict == Verdict.HARAM:
            return result

        # A Halal ingredient has no triggers, so this only collects Doubtful ones.
        for trigger in result.triggers:
            if trigger.name not in seen_names:
                seen_names.add(trigger.name)
                doubtful_candidates.append(trigger)

    # An unknown ingredient could be Haram, so a certification must not hide it.
    has_unknown: bool = any(not candidate.matched for candidate in doubtful_candidates)

    is_incomplete: bool = _looks_incomplete(tokens, product_name, all_ingredients)
    if is_incomplete and not doubtful_candidates:
        # Without this, the product would be Halal. The user still needs a reason.
        doubtful_candidates.append(
            TriggeredIngredient(name=tokens[0], reason=_INCOMPLETE_LABEL_REASON, matched=False)
        )

    if brand and not has_unknown and not is_incomplete:
        cert: Certification | None = Certification.objects.filter(
            brand__iexact=brand, certified=True
        ).first()
        if cert:
            return ClassificationResult(
                verdict=Verdict.HALAL,
                certifying_body=cert.get_certifying_body_display(),
            )

    if not doubtful_candidates:
        return ClassificationResult(verdict=Verdict.HALAL)

    return ClassificationResult(verdict=Verdict.DOUBTFUL, triggers=doubtful_candidates)
