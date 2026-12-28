from backend.services.planner.budget_levels import traveler_level
from backend.services.planner.budget_constants import (
    HOTEL_COST,
    FOOD_COST,
    ACTIVITY_COST,
    TRANSPORT_COST,
    EMERGENCY_PERCENT,
)


NO_CAP_STATUS = "No budget cap set"


def apply_budget_cap(budget, cap):
    """
    Sets the total, remaining amount and status from the user's own budget cap.
    Without a cap (None or 0) there is no total or remaining amount, only the estimate.
    """
    cap = round(float(cap)) if cap else None
    estimate = budget.get("estimated_cost") or 0
    budget["budget_set_by_user"] = cap is not None
    budget["total_budget"] = cap
    if cap is None:
        budget["remaining"] = None
        budget["status"] = NO_CAP_STATUS
        budget["budget_utilization_pct"] = None
        return budget

    remaining = cap - estimate
    budget["remaining"] = remaining
    if remaining < 0:
        budget["status"] = "Over Budget"
    elif remaining > cap * 0.15:
        budget["status"] = "Under Budget"
    else:
        budget["status"] = "Near Budget"
    budget["budget_utilization_pct"] = round(estimate / cap * 100, 1)
    return budget


def calculate_budget(
    travelers,
    days,
    travel_mode,
    hotels,
    places,
    scheduled_activity_count=None,
    total_budget=None,
    custom_transport_cost=None,
):
    days = max(1, int(days) if days else 1)
    traveler_count = max(1, len(travelers) if travelers else 1)

    # Resolve true scheduled activity count
    if scheduled_activity_count is not None:
        activity_count = max(0, int(scheduled_activity_count))
    elif isinstance(places, dict):
        activity_count = sum(len(v) for v in places.values() if isinstance(v, list))
    elif isinstance(places, list):
        # If passed the full candidate pool rather than scheduled items, cap to expected itinerary capacity
        if len(places) > days * 4:
            activity_count = days * 3
        else:
            activity_count = len(places)
    else:
        activity_count = days * 3

    # Resolve transport pricing
    mode_key = str(travel_mode).lower().strip()
    if custom_transport_cost is not None and custom_transport_cost > 0:
        overall_transport_cost = round(float(custom_transport_cost))
        transport_per_person = round(overall_transport_cost / traveler_count)
    else:
        transport_unit = TRANSPORT_COST.get(mode_key, 1000)
        transport_per_person = transport_unit * days
        overall_transport_cost = transport_per_person * traveler_count

    hotel_cost = 0
    food_cost = 0
    transport_cost = 0
    activity_cost = 0
    per_person = []

    # If travelers is empty, synthesize a default profile
    safe_travelers = travelers if travelers and len(travelers) > 0 else [{"name": "Traveler 1", "budget": "Medium"}]

    for traveler in safe_travelers:
        hotel = HOTEL_COST[traveler_level(traveler, "hotel_tier")] * days
        food = FOOD_COST[traveler_level(traveler, "food_tier")] * days
        activities = round((ACTIVITY_COST[traveler_level(traveler, "activity_tier")] * activity_count) / traveler_count)
        transport = transport_per_person

        share = hotel + food + activities + transport

        hotel_cost += hotel
        food_cost += food
        activity_cost += activities
        transport_cost += transport

        per_person.append(
            {
                "name": traveler.get("name", "Traveler"),
                "share": round(share),
            }
        )

    # Use overall_transport_cost to guarantee exact consistency if custom override was passed
    if custom_transport_cost is not None and custom_transport_cost > 0:
        transport_cost = overall_transport_cost

    subtotal = hotel_cost + food_cost + transport_cost + activity_cost
    emergency = round(subtotal * EMERGENCY_PERCENT)
    estimated_total = subtotal + emergency

    # Include the emergency buffer so the shares add up to the estimate
    for person in per_person:
        person["share"] = round(person["share"] * (1.0 + EMERGENCY_PERCENT))

    average_per_person = round(estimated_total / traveler_count)
    average_per_day = round(estimated_total / days)
    category_total = max(1, estimated_total)

    return apply_budget_cap({
        "estimated_cost": estimated_total,
        "average_per_day": average_per_day,
        "average_per_person": average_per_person,
        "categories": {
            "hotel": round(hotel_cost),
            "food": round(food_cost),
            "transport": round(transport_cost),
            "activities": round(activity_cost),
            "emergency": round(emergency),
        },
        "category_percentage": {
            "hotel": round(hotel_cost / category_total * 100),
            "food": round(food_cost / category_total * 100),
            "transport": round(transport_cost / category_total * 100),
            "activities": round(activity_cost / category_total * 100),
            "emergency": round(emergency / category_total * 100),
        },
        "per_person": per_person,
    }, total_budget)
