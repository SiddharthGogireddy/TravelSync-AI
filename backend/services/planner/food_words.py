"""Recognises places to eat or drink by whole words, so 'Maqbara' or 'Barabar' is not a bar."""

import unicodedata
from typing import Any, Dict, Iterable, List

from backend.services.planner.constraint_engine import _contains_phrase, _word_tokens

FOOD_WORDS = (
    "food", "seafood", "restaurant", "cafe", "cafeteria", "dhaba", "dining", "bar", "barbecue", "barbeque",
    "bistro", "bakery", "kitchen",
)
_FOOD_CATEGORIES = {"restaurant", "cafe", "foods", "food", "fast food", "dining", "bakery", "pub", "pubs", "bar", "bars"}


def _tokens(text: Any) -> List[str]:
    plain = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode()  # Café -> Cafe
    return _word_tokens(plain)


def has_word(place: Dict[str, Any], words: Iterable[str]) -> bool:
    """True if the place's name or category contains one of the words as a whole word (plurals allowed)."""
    fields = [_tokens(place.get("name")), _tokens(place.get("category"))]
    return any(_contains_phrase(field, _tokens(word)) for word in words for field in fields)


def is_food_place(place: Dict[str, Any]) -> bool:
    return has_word(place, FOOD_WORDS)


def category_matches(category: str, wanted: Iterable[str]) -> bool:
    """Whether a place category fits one of an interest's categories. Food and drink ones need a whole word."""
    category = (category or "").lower()
    for name in (w.lower() for w in wanted):
        if name in _FOOD_CATEGORIES:
            if _contains_phrase(_tokens(category), _tokens(name)):
                return True
        elif name in category or category in name:
            return True
    return False
