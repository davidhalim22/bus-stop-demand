"""Time-weighted occupancy and entry-rate estimates. Old snapshots lack movement data."""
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


def hourly_trend(records, tz_offset_hours=DEFAULT_TZ_OFFSET_HOURS, since=None):
    """Attribute movement to the event hour and exposure to the preceding interval."""
    hours = [dict(hour=h, samples=0, entries=0, exits=0, observed_seconds=0.0)
             for h in range(24)]
    sums = [0] * 24
    weighted = [0.0] * 24
    for r in records:
        end = parse_iso_utc(r["observed_at"])
        h = local_hour(end, tz_offset_hours)
        hours[h]["samples"] += 1
        sums[h] += r["count"]
        if r.get("entries") is None:
            continue
        hours[h]["entries"] += r["entries"]
        hours[h]["exits"] += r["exits"]
        previous = r["count"] - r["entries"] + r["exits"]
        start = end - timedelta(seconds=r["observed_seconds"])
        if since is not None:
            start = max(start, since)
        while start < end:
            boundary = start.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
            finish = min(end, boundary)
            seconds = (finish - start).total_seconds()
            bucket = local_hour(start, tz_offset_hours)
            hours[bucket]["observed_seconds"] += seconds
            weighted[bucket] += previous * seconds
            start = finish
    for h, bucket in enumerate(hours):
        seconds = bucket["observed_seconds"]
        n = bucket["samples"]
        average = weighted[h] / seconds if seconds else (sums[h] / n if n else None)
        bucket["avg_count"] = round(average, 2) if average is not None else None
    return hours


def suggest(records, now_utc, current_count, tz_offset_hours=DEFAULT_TZ_OFFSET_HOURS,
            *, target=4, max_wait=MAX_WAIT_MIN, min_minutes=10):
    """Apply the configured policy to one stop's history within the lookback window."""
    hour = local_hour(now_utc, tz_offset_hours)
    if any(r.get("entries") is not None for r in records):
        bucket = hourly_trend(records, tz_offset_hours, now_utc - timedelta(days=LOOKBACK_DAYS))[hour]
        minutes = bucket["observed_seconds"] / 60
        rate = bucket["entries"] / minutes if minutes else None
        result = dict(method="arrival_rate", hour_local=hour, samples=bucket["samples"],
                      typical_count=bucket["avg_count"], observation_minutes=round(minutes, 3),
                      arrivals_per_minute=rate, target_passengers=target, max_wait_min=max_wait,
                      potential_passengers=None, suggested_wait_min=None, expected_arrivals=None)
        if minutes < min_minutes:
            result["reason"] = f"insufficient tracked time ({minutes:.1f} of {min_minutes} min)"
        elif not rate:
            result["reason"] = "no arrivals during the observed time"
        else:
            expected = min(target, rate * max_wait)
            potential = math.floor(round(expected, 9))
            # Scale the wait by the fraction of the target forecast over the full
            # window. At busy stops the target may be reached sooner.
            wait_budget = math.ceil(max_wait * potential / target)
            minutes_to_target = max(1, math.ceil(round(target / rate, 9)))
            result.update(suggested_wait_min=min(wait_budget, minutes_to_target),
                          potential_passengers=potential,
                          expected_arrivals=round(expected, 4))
        return result

    # Backwards compatibility for an unupgraded stop with snapshots only.
    same_hour = [
        r["count"]
        for r in records
        if local_hour(parse_iso_utc(r["observed_at"]), tz_offset_hours) == hour
    ]
    result = {
        "method": "occupancy",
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
    wait = min(max_wait, math.ceil(potential * SECONDS_PER_PASSENGER / 60))
    result.update(
        typical_count=round(typical, 2),
        potential_passengers=potential,
        suggested_wait_min=wait,
    )
    return result
