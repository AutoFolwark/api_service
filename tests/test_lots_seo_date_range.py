from datetime import datetime, timedelta, timezone

import pytest

from aws_lambda_functions.lots_seo_lambda_handler import (
    DELETED_LOT_LOOKBACK_DAYS,
    UPDATED_LOT_LOOKBACK_DAYS,
    _get_date_range,
)
from aws_lambda_functions.setup_all_lots_lambda_handler import (
    FullLoadMode,
    _mode_from_event,
)


def test_updated_lot_date_from_stays_within_three_days():
    now = datetime(2026, 11, 2, 19, 2, tzinfo=timezone.utc)

    date_from, date_to = _get_date_range(UPDATED_LOT_LOOKBACK_DAYS, now)

    assert (date_from, date_to) == ("2026-10-31", "2026-11-03")
    parsed_from = datetime.strptime(date_from, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    assert now - parsed_from < timedelta(days=3)


def test_deleted_lot_range_keeps_three_day_lookback():
    now = datetime(2026, 11, 2, 19, 2, tzinfo=timezone.utc)

    date_from, date_to = _get_date_range(DELETED_LOT_LOOKBACK_DAYS, now)

    assert (date_from, date_to) == ("2026-10-30", "2026-11-03")


def test_date_to_is_tomorrow_so_today_is_included():
    now = datetime(2026, 12, 31, 23, 59, tzinfo=timezone.utc)

    _date_from, date_to = _get_date_range(UPDATED_LOT_LOOKBACK_DAYS, now)

    assert date_to == "2027-01-01"


@pytest.mark.parametrize(
    ("event", "mode"),
    [
        (None, FullLoadMode.VERIFY),
        ({}, FullLoadMode.VERIFY),
        ({"mode": "verify"}, FullLoadMode.VERIFY),
        ({"mode": "bootstrap"}, FullLoadMode.BOOTSTRAP),
    ],
)
def test_full_load_mode_comes_from_the_event(event, mode):
    assert _mode_from_event(event) is mode


def test_unknown_full_load_mode_is_rejected():
    with pytest.raises(ValueError):
        _mode_from_event({"mode": "replace"})
