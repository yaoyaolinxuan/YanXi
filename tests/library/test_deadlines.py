import unittest
from unittest.mock import patch
from backend.library import deadlines


class DeadlinesTest(unittest.TestCase):
    def test_aoe_deadline_rolls_over_to_the_next_day_in_beijing(self):
        from backend.library.deadlines import beijing_time

        self.assertEqual(
            beijing_time("2027-01-22 23:59:59", "AoE"),
            "2027-01-23T19:59:59+08:00",
        )

    def test_signed_offset_with_minutes_is_preserved(self):
        from backend.library.deadlines import beijing_time

        self.assertEqual(
            beijing_time("2027-01-22 23:59:59", "UTC+5:30"),
            "2027-01-23T02:29:59+08:00",
        )

    def test_pacific_time_observes_daylight_saving(self):
        from backend.library.deadlines import beijing_time
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        try:
            ZoneInfo("America/Los_Angeles")
        except ZoneInfoNotFoundError:
            self.skipTest("Pacific timezone data is unavailable")
        self.assertEqual(
            beijing_time("2027-01-22 12:00:00", "PT"),
            "2027-01-23T04:00:00+08:00",
        )
        self.assertEqual(
            beijing_time("2027-07-22 12:00:00", "PT"),
            "2027-07-23T03:00:00+08:00",
        )

    def test_tbd_stays_unknown_and_unsupported_timezones_are_rejected(self):
        from backend.library.deadlines import beijing_time

        self.assertIsNone(beijing_time("TBD", "UTC+8"))
        with self.assertRaises(ValueError):
            beijing_time("2027-01-22 23:59:59", "UNKNOWN")

    def test_custom_calendar_preserves_rounds_and_original_timezones(self):
        items = [{"name":"征稿", "url":"https://example.org", "timeline":[
            {"abstract_deadline":"2027-06-01", "deadline":"2027-06-12T00:01Z"},
            {"deadline":"TBD", "comment":"第二轮"}]}]
        deadlines.validate_deadlines(items)
        with patch.object(deadlines, "get_profile", return_value={"deadlines":items}):
            data = deadlines.load_deadlines()
        self.assertEqual(data["default_conferences"], ["征稿"])
        rounds = data["conferences"][0]["editions"][0]["rounds"]
        self.assertEqual(rounds[0]["milestones"][0]["beijing"], "2027-06-01T23:59:59+08:00")
        self.assertEqual(rounds[0]["milestones"][1]["beijing"], "2027-06-12T08:01:00+08:00")
        self.assertIsNone(rounds[1]["milestones"][0]["beijing"])

    def test_empty_calendar_and_invalid_settings(self):
        with patch.object(deadlines, "get_profile", return_value={}):
            self.assertFalse(deadlines.load_deadlines()["conferences"])
        item = {"name":"专刊", "deadline":"2027-05-02"}
        for bad in ([item,item], [{}], [dict(item, deadline="2027-02-30")],
                    [dict(item, url="javascript:void(0)")], [dict(item, timezone="bad")]):
            with self.assertRaises(ValueError):
                deadlines.validate_deadlines(bad)


if __name__ == "__main__":
    unittest.main()
