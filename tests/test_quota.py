"""The daily AI limit's day boundary: a Nepal day runs midnight to midnight at UTC+5:45."""
from datetime import datetime, timezone

from app.services.quota import day_start


def test_day_starts_at_nepal_midnight():
    # 18:14 UTC on the 14th is 23:59 in Nepal: still the 14th, which began at 18:15 UTC on the 13th
    assert day_start(datetime(2026, 12, 14, 18, 14, tzinfo=timezone.utc)).astimezone(timezone.utc) == datetime(2026, 12, 13, 18, 15, tzinfo=timezone.utc)
    # one minute later it is the 15th
    assert day_start(datetime(2026, 12, 14, 18, 15, tzinfo=timezone.utc)).astimezone(timezone.utc) == datetime(2026, 12, 14, 18, 15, tzinfo=timezone.utc)
