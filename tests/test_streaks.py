from datetime import date, timedelta
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from streaks import year_streaks, merge_archive


class StreakTests(unittest.TestCase):
    def test_verified_archives_survive_rotated_account_history(self):
        self.assertEqual(merge_archive({2025: None, 2026: 500}, {"2025": 250, "2026": 450}), {2025: 250, 2026: 500})

    def test_streak_accumulates_across_years(self):
        start = date(2025, 4, 26)
        end = start + timedelta(days=499)
        metadata = {"longestStreak": {"startDate": str(start), "endDate": str(end), "length": 500}}
        self.assertEqual(year_streaks(metadata, {}, [2025, 2026], end), {2025: 250, 2026: 500})

    def test_ended_streak_remains_in_longest_summary(self):
        metadata = {"previousStreak": {"startDate": "2025-12-29", "endDate": "2026-01-02", "length": 5}}
        self.assertEqual(year_streaks(metadata, {}, [2025, 2026], date(2026, 11, 27)), {2025: 3, 2026: 5})
        self.assertEqual(year_streaks(metadata, {}, [2026], date(2026, 11, 27), "active"), {2026: 0})

    def test_frozen_days_do_not_inflate_streak(self):
        metadata = {"longestStreak": {"startDate": "2025-12-29", "endDate": "2026-01-02", "length": 3}}
        history = {"2025-12-29": 10, "2025-12-30": None, "2025-12-31": 20, "2026-01-01": 0, "2026-01-02": 30}
        self.assertEqual(year_streaks(metadata, history, [2025, 2026], date(2026, 11, 27)), {2025: 2, 2026: 3})

    def test_missing_daily_coverage_is_not_guessed(self):
        metadata = {"longestStreak": {"startDate": "2025-12-29", "endDate": "2026-01-02", "length": 3}}
        history = {"2025-12-29": 10}
        self.assertEqual(year_streaks(metadata, history, [2025, 2026], date(2026, 11, 27)), {2025: None, 2026: 3})

    def test_future_longest_does_not_overwrite_prior_year_streak(self):
        metadata = {
            "longestStreak": {"startDate": "2026-01-01", "endDate": "2026-01-10", "length": 10},
            "previousStreak": {"startDate": "2025-12-01", "endDate": "2025-12-05", "length": 5},
        }
        self.assertEqual(year_streaks(metadata, {}, [2025, 2026], date(2026, 11, 27)), {2025: 5, 2026: 10})


if __name__ == "__main__":
    unittest.main()
