import sys
import unittest
from datetime import timedelta
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Bot"))

import Main


class DurationTests(unittest.TestCase):
    def test_relative_duration_is_supported(self):
        self.assertEqual(Main.parse_duration("2h"), timedelta(hours=2))

    def test_absolute_text_is_rejected_as_repeat_interval(self):
        self.assertIsNone(Main.parse_repeat_interval("tomorrow"))
        self.assertIsNone(Main.parse_repeat_interval("2027-01-01"))

    def test_repeat_interval_must_be_positive(self):
        self.assertIsNone(Main.parse_repeat_interval("0h"))
        self.assertEqual(Main.parse_repeat_interval("7d"), timedelta(days=7))


class TargetTests(unittest.TestCase):
    def test_role_and_user_mentions_are_built(self):
        targets = "role:123,user:456"
        self.assertEqual(Main.build_target_mentions(targets), "<@&123> <@456>")


if __name__ == "__main__":
    unittest.main()
