"""Demand analysis + waiting-time rule (Demand Analysis and Recommendation Service [S]).

THE RULE (FR-04) - the numbers below are team ASSUMPTIONS to validate with driver interviews:
  1. Take all records for this stop from the last LOOKBACK_DAYS days that fall in the
     same local hour-of-day as "now".
  2. typical = mean of their counts. Needs at least MIN_RECORDS records, otherwise NA.
  3. potential_passengers = max(0, round(typical - current_count))
  4. suggested_wait_min = min(MAX_WAIT_MIN, ceil(potential * SECONDS_PER_PASSENGER / 60))
"""
import math
from datetime import datetime, timedelta, timezone

LOOKBACK_DAYS = 28
MIN_RECORDS = 10
SECONDS_PER_PASSENGER = 30
MAX_WAIT_MIN = 5
DEFAULT_TZ_OFFSET_HOURS = 7  # Jakarta (WIB)


def parse_iso_utc(value):
    """Parse an ISO-8601 string into an aware UTC datetime. Raises ValueError if invalid."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("timestamp must be a non-empty ISO-8601 string")
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def to_iso_z(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def local_hour(dt_utc, tz_offset_hours=DEFAULT_TZ_OFFSET_HOURS):
    return (dt_utc + timedelta(hours=tz_offset_hours)).hour


def hourly_trend(records, tz_offset_hours=DEFAULT_TZ_OFFSET_HOURS):
    """FR-03: average count and sample size for each local hour (0-23)."""
    buckets = {h: [] for h in range(24)}
    for r in records:
        h = local_hour(parse_iso_utc(r["observed_at"]), tz_offset_hours)
        buckets[h].append(r["count"])
    return [
        {
            "hour": h,
            "avg_count": round(sum(v) / len(v), 2) if v else None,
            "samples": len(v),
        }
        for h, v in buckets.items()
    ]


def suggest(records, now_utc, current_count, tz_offset_hours=DEFAULT_TZ_OFFSET_HOURS):
    """FR-04: apply the rule above. `records` should already be limited to LOOKBACK_DAYS."""
    hour = local_hour(now_utc, tz_offset_hours)
    same_hour = [
        r["count"]
        for r in records
        if local_hour(parse_iso_utc(r["observed_at"]), tz_offset_hours) == hour
    ]
    result = {
        "hour_local": hour,
        "samples": len(same_hour),
        "typical_count": None,
        "potential_passengers": None,
        "suggested_wait_min": None,
    }
    if len(same_hour) < MIN_RECORDS:
        result["reason"] = f"insufficient history ({len(same_hour)} < {MIN_RECORDS} records)"
        return result

    typical = sum(same_hour) / len(same_hour)
    potential = max(0, math.floor(typical - current_count + 0.5))
    wait = min(MAX_WAIT_MIN, math.ceil(potential * SECONDS_PER_PASSENGER / 60))
    result.update(
        typical_count=round(typical, 2),
        potential_passengers=potential,
        suggested_wait_min=wait,
    )
    return result