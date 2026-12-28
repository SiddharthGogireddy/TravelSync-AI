"""
Budget levels: the one place that turns what the form sends (Low / Medium / High)
into the levels the price tables use (Budget / Medium / Luxury).
"""

from typing import Any

_LEVELS = {
    "low": "Budget",
    "budget": "Budget",
    "medium": "Medium",
    "high": "Luxury",
    "luxury": "Luxury",
}


class UnknownBudgetLevel(ValueError):
    """The budget level is not one the planner has prices for."""


def normalize_budget_level(value: Any) -> str:
    """'High' or 'luxury' -> 'Luxury'. Raises UnknownBudgetLevel for anything unknown."""
    level = _LEVELS.get(str(value).strip().lower())
    if level is None:
        raise UnknownBudgetLevel(f"Unknown budget level '{value}'. Choose Low, Medium or High.")
    return level


def traveler_level(traveler: dict, category_field: str = "") -> str:
    """
    A traveler's level, or their own level for one category (e.g. 'hotel_tier', set by the
    constraint repair). Travelers saved with no level at all are priced as Medium.
    """
    value = traveler.get(category_field) if category_field else None
    if value is None:
        value = traveler.get("budget")
    return "Medium" if value is None else normalize_budget_level(value)
