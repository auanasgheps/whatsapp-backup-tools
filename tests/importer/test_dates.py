from datetime import datetime

import pytest
from wab_import.dates import AmbiguousDateOrder, DateFormat, detect_format, parse_timestamp

pytestmark = pytest.mark.importer


@pytest.mark.parametrize(
    "pairs, order",
    [
        ([("13/05/2023", "10:00")], "dmy"),
        ([("05/13/2023", "10:00")], "mdy"),
        ([("2023-05-13", "10:00")], "ymd"),
        ([("2023/05/13", "10:00")], "ymd"),
    ],
)
def test_detect_unambiguous_order(pairs, order):
    assert detect_format(pairs).order == order


def test_all_ambiguous_chronological_only_dmy():
    # dmy: Apr 5, May 5, Jun 1 (ok); mdy: May 4, May 5, Jan 6 (goes backwards)
    pairs = [("05/04/23", "10:00"), ("05/05/23", "10:00"), ("01/06/23", "10:00")]
    assert detect_format(pairs).order == "dmy"


def test_all_ambiguous_chronological_only_mdy():
    # mdy: Apr 5, May 5, Jun 1 (ok); dmy: 4 May, 5 May, 6 Jan (goes backwards)
    pairs = [("04/05/23", "10:00"), ("05/05/23", "10:00"), ("06/01/23", "10:00")]
    assert detect_format(pairs).order == "mdy"


def test_both_monotonic_is_ambiguous():
    pairs = [("02/01/23", "10:00"), ("03/01/23", "10:00"), ("04/01/23", "10:00")]
    with pytest.raises(AmbiguousDateOrder, match="--date-order"):
        detect_format(pairs)


def test_ambiguous_raises():
    with pytest.raises(AmbiguousDateOrder):
        detect_format([("01/02/23", "10:00")])


def test_forced_order_wins():
    pairs = [("01/02/23", "10:00")]
    fmt = detect_format(pairs, forced_order="mdy")
    assert fmt.order == "mdy"
    assert parse_timestamp("01/02/23", "10:00", fmt) == datetime(2023, 1, 2, 10, 0)


def test_hour12_detected():
    assert detect_format([("13/05/2023", "10:05 PM")]).hour12 is True
    assert detect_format([("13/05/2023", "22:05")]).hour12 is False


def test_midnight_and_noon():
    fmt = DateFormat("dmy", True)
    assert parse_timestamp("13/05/2023", "12:30 AM", fmt).hour == 0
    assert parse_timestamp("13/05/2023", "12:30 PM", fmt).hour == 12
    assert parse_timestamp("13/05/2023", "1:30 PM", fmt).hour == 13
    assert parse_timestamp("13/05/2023", "12:30:15\u202fa.m.", fmt) == datetime(
        2023, 5, 13, 0, 30, 15
    )
    assert parse_timestamp("13/05/2023", "12:30\u00a0p.m.", fmt).hour == 12
    assert parse_timestamp("13/05/2023", "9:05 pm", fmt) == datetime(2023, 5, 13, 21, 5)


def test_two_digit_year_and_dot_separator():
    fmt = DateFormat("dmy", False)
    assert parse_timestamp("13.05.23", "09:07", fmt) == datetime(2023, 5, 13, 9, 7)
    assert parse_timestamp("3-5-2023", "9:07:08", fmt) == datetime(2023, 5, 3, 9, 7, 8)


def test_ymd_parse():
    fmt = DateFormat("ymd", False)
    assert parse_timestamp("2023-05-13", "09:07", fmt) == datetime(2023, 5, 13, 9, 7)


def test_invalid_calendar_date_excludes_order():
    # 04/30 is only valid as mdy; 30/02 is valid in no order at all.
    assert detect_format([("04/30/2023", "10:00"), ("01/05/2023", "10:00")]).order == "mdy"
    assert detect_format([("13/05/2023", "10:00"), ("01/05/2023", "10:00")]).order == "dmy"


def test_impossible_date_raises_value_error():
    with pytest.raises(ValueError):
        detect_format([("30/02/2023", "10:00")])


def test_unparseable_raises_value_error():
    with pytest.raises(ValueError):
        detect_format([("garbage", "10:00")])
