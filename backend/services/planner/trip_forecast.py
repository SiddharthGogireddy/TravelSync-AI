"""Matches a weather forecast to the real dates of a trip, one entry per trip day."""

from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

FORECAST_HORIZON_DAYS = 16  # how far ahead Open-Meteo forecasts

_NO_FORECAST = {
    "beyond_horizon": f"No forecast yet (available up to {FORECAST_HORIZON_DAYS} days ahead)",
    "past_date": "No forecast (date has passed)",
    "unavailable": "No forecast (weather service unavailable)",
    "not_saved": "No forecast was saved for this date",
}


def parse_trip_date(value: Any) -> Optional[date]:
    try:
        return datetime.strptime(str(value or "").strip(), "%Y-%m-%d").date()
    except ValueError:
        return None


def forecast_by_date(response: Optional[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Open-Meteo's daily lists as {date: {"max_temp", "min_temp", "weather_code"}}."""
    daily = (response or {}).get("daily") or {}

    def value(key, i):
        values = daily.get(key) or []
        return values[i] if i < len(values) else None

    return {
        day: {
            "max_temp": value("temperature_2m_max", i),
            "min_temp": value("temperature_2m_min", i),
            "weather_code": value("weathercode", i),
        }
        for i, day in enumerate(daily.get("time") or [])
    }


def weather_for_trip_days(
    forecasts: Dict[str, Dict[str, Any]],
    start_date: Any,
    day_numbers: List[int],
    destination: Optional[str] = None,
    missing_status: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """
    One entry per trip day, holding the forecast for that day's real date. Days without a
    forecast get empty values and a 'status' and 'condition' saying why.
    A trip without a start date is planned as if it starts on the first forecast day (today).
    """
    from backend.services.external.weather_service import wmo_code_to_condition

    dates = sorted(forecasts)
    today = datetime.now(timezone.utc).date()
    first_day = parse_trip_date(start_date) or (parse_trip_date(dates[0]) if dates else today)

    result = []
    for number in day_numbers:
        day = first_day + timedelta(days=number - 1)
        found = forecasts.get(day.isoformat())
        entry = {"day": number, "date": day.isoformat()}
        if destination:
            entry["destination"] = destination
        if found and found.get("weather_code") is not None:
            entry.update(found, status="available",
                         condition=wmo_code_to_condition(found["weather_code"])["description"])
        else:
            if missing_status:
                status = missing_status
            elif dates:
                status = "beyond_horizon" if day.isoformat() > dates[-1] else \
                         "past_date" if day.isoformat() < dates[0] else "unavailable"
            else:
                status = "beyond_horizon" if (day - today).days >= FORECAST_HORIZON_DAYS else \
                         "past_date" if day < today else "unavailable"
            entry.update(max_temp=None, min_temp=None, weather_code=None, status=status,
                         condition=_NO_FORECAST[status])
        entry["description"] = entry["condition"]
        result.append(entry)
    return result


def describe_missing_forecast(weather: List[Dict[str, Any]]) -> str:
    """'No forecast for Day 2 (2027-02-01), ...' or '' when every day has one."""
    missing = [w for w in weather if w.get("status", "available") != "available"]
    if not missing:
        return ""
    days = ", ".join(f"Day {w.get('day')} ({w.get('date')})" for w in missing)
    ahead = all(w["status"] == "beyond_horizon" for w in missing)
    why = f": forecasts only reach {FORECAST_HORIZON_DAYS} days ahead" if ahead else ""
    return f"No forecast for {days}{why}. Not planned around the weather."
