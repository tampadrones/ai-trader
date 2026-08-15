"""Data/calendar semantics tests; no strategy returns are calculated."""

from datetime import datetime, timezone
from decimal import Decimal
import importlib.util
from pathlib import Path
import unittest

_module_path = Path(__file__).parents[2] / "ai_trader" / "research" / "tlt_semantics.py"
_spec = importlib.util.spec_from_file_location("tlt_semantics", _module_path)
_module = importlib.util.module_from_spec(_spec)
assert _spec and _spec.loader
_spec.loader.exec_module(_module)
DataSemanticsError = _module.DataSemanticsError
assert_signal_before_entry = _module.assert_signal_before_entry
dividends_through_cutoff = _module.dividends_through_cutoff
exact_bar = _module.exact_bar
point_in_time_total_return = _module.point_in_time_total_return
scheduled_window_is_usable = _module.scheduled_window_is_usable
split_factor_through_cutoff = _module.split_factor_through_cutoff
validate_bars = _module.validate_bars


UTC = timezone.utc


def ts(value: str) -> datetime:
    return datetime.fromisoformat(value).replace(tzinfo=UTC)


def bars(*times: str):
    return [
        {"timestamp": ts(value), "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.5}
        for value in times
    ]


class SemanticsTests(unittest.TestCase):
    def test_zero_dividend_return(self):
        self.assertEqual(point_in_time_total_return(100, 105), Decimal("0.05"))

    def test_positive_dividend_unchanged_price(self):
        self.assertEqual(point_in_time_total_return(100, 100, [2]), Decimal("0.02"))

    def test_positive_dividend_rising_price(self):
        self.assertEqual(point_in_time_total_return(100, 110, [2]), Decimal("0.12"))

    def test_positive_dividend_falling_price(self):
        self.assertEqual(point_in_time_total_return(100, 90, [2]), Decimal("-0.08"))

    def test_two_for_one_split_without_economic_return(self):
        self.assertEqual(
            point_in_time_total_return(100, 50, split_from=1, split_to=2), Decimal("0")
        )

    def test_split_plus_distribution(self):
        self.assertEqual(
            point_in_time_total_return(100, 50, [1], split_from=1, split_to=2),
            Decimal("0.02"),
        )

    def test_multiple_distributions(self):
        self.assertEqual(point_in_time_total_return(100, 100, [1, 2]), Decimal("0.03"))

    def test_normal_session_and_exact_bar(self):
        rows = bars("2024-01-31T14:30:00", "2024-01-31T20:00:00")
        self.assertEqual(exact_bar(rows, ts("2024-01-31T14:30:00"))["open"], 100.0)
        self.assertTrue(
            scheduled_window_is_usable(
                ts("2024-01-31T14:30:00"), ts("2024-01-31T21:00:00"),
                ts("2024-01-31T20:00:00"), ts("2024-01-31T21:00:00"),
            )
        )

    def test_early_close_window_is_not_substituted(self):
        self.assertFalse(
            scheduled_window_is_usable(
                ts("2024-11-29T14:30:00"), ts("2024-11-29T18:00:00"),
                ts("2024-11-29T20:00:00"), ts("2024-11-29T21:00:00"),
            )
        )

    def test_holiday_weekend_transition_is_represented_by_schedule_input(self):
        rows = bars("2024-07-03T13:30:00", "2024-07-05T13:30:00")
        self.assertEqual(validate_bars(rows)[0]["timestamp"], ts("2024-07-03T13:30:00"))
        with self.assertRaisesRegex(DataSemanticsError, "required exact bar"):
            exact_bar(rows, ts("2024-07-04T13:30:00"))

    def test_dst_timestamps_are_absolute_and_not_fixed_offsets(self):
        winter = datetime.fromisoformat("2024-01-31T15:00:00-05:00")
        summer = datetime.fromisoformat("2024-07-31T15:00:00-04:00")
        self.assertEqual(winter.utcoffset().total_seconds(), -5 * 3600)
        self.assertEqual(summer.utcoffset().total_seconds(), -4 * 3600)

    def test_missing_and_duplicate_bars_fail(self):
        with self.assertRaisesRegex(DataSemanticsError, "required exact bar"):
            exact_bar(bars("2024-01-31T20:00:00"), ts("2024-01-31T20:05:00"))
        with self.assertRaisesRegex(DataSemanticsError, "duplicate"):
            validate_bars(bars("2024-01-31T20:00:00", "2024-01-31T20:00:00"))

    def test_signal_is_strictly_before_entry(self):
        assert_signal_before_entry([ts("2024-01-30T21:00:00")], ts("2024-01-31T20:00:00"))
        with self.assertRaisesRegex(DataSemanticsError, "strictly before"):
            assert_signal_before_entry(
                [ts("2024-01-31T20:00:00")], ts("2024-01-31T20:00:00")
            )

    def test_dividend_ex_date_cutoff_is_point_in_time(self):
        dividends = [
            {"ex_date": "2024-01-15", "cash_amount": 1.0},
            {"ex_date": "2024-02-01", "cash_amount": 1.0},
            {"ex_date": "2024-01-20", "declaration_date": "2024-02-01", "cash_amount": 1.0},
        ]
        selected = dividends_through_cutoff(dividends, datetime(2024, 1, 31).date())
        self.assertEqual([row["ex_date"] for row in selected], ["2024-01-15"])

    def test_future_split_does_not_adjust_cutoff_observation(self):
        splits = [
            {"effective_date": "2024-01-20", "split_from": 1, "split_to": 2},
            {"effective_date": "2024-02-20", "split_from": 1, "split_to": 3},
        ]
        self.assertEqual(split_factor_through_cutoff(splits, datetime(2024, 1, 31).date()), 2.0)


if __name__ == "__main__":
    unittest.main()
