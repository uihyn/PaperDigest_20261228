import datetime as dt
import unittest

from paperdigest import config, periods

from helpers import sample_config

D = dt.date


class PeriodTest(unittest.TestCase):
    def test_ranges(self):
        w = periods.weekly(D(2026, 12, 21))
        self.assertEqual((w.start, w.end, w.id), (D(2026, 12, 14), D(2026, 12, 20), "weekly-2026-12-21"))
        m = periods.monthly(D(2027, 1, 1))
        self.assertEqual((m.start, m.end), (D(2026, 12, 1), D(2026, 12, 31)))
        q = periods.quarterly(D(2027, 1, 1))
        self.assertEqual((q.start, q.end), (D(2026, 10, 1), D(2026, 12, 31)))
        self.assertTrue(q.contains("2026-11-05"))
        self.assertFalse(q.contains("2027-01-01"))
        for p in (w, m, q):
            self.assertEqual(periods.parse_id(p.id), p)

    def test_due(self):
        cfg = sample_config()
        self.assertEqual([p.kind for p in periods.due_on(D(2026, 12, 21), cfg)], ["weekly"])
        self.assertEqual([p.kind for p in periods.due_on(D(2026, 12, 22), cfg)], [])
        self.assertEqual(sorted(p.kind for p in periods.due_on(D(2027, 1, 1), cfg)), ["monthly", "quarterly"])
        self.assertEqual(sorted(p.kind for p in periods.due_on(D(2027, 2, 1), cfg)), ["monthly", "weekly"])
        thursday = config.parse('[weekly]\nweekday = "목"\n')
        self.assertEqual([p.kind for p in periods.due_on(D(2026, 12, 24), thursday)], ["weekly"])

    def test_recent(self):
        cfg = sample_config()
        ids = [p.id for p in periods.recent(D(2026, 12, 23), cfg, back=6, ahead=0)]
        self.assertEqual(ids, ["weekly-2026-12-21"])
        ids = [p.id for p in periods.recent(D(2026, 12, 31), cfg, back=0, ahead=1)]
        self.assertEqual(sorted(ids), ["monthly-2027-01-01", "quarterly-2027-01-01"])

    def test_mail_names(self):
        w = periods.weekly(D(2026, 12, 21))
        self.assertEqual((w.mail_name, w.short_label), ("주간 주목 논문", "12월 14~20일"))
        self.assertEqual(periods.weekly(D(2027, 1, 4)).short_label, "12월 28일~1월 3일")
        m = periods.monthly(D(2027, 1, 1))
        self.assertEqual((m.mail_name, m.short_label), ("월간 주목 논문", "2026년 12월"))
        q = periods.quarterly(D(2027, 1, 1))
        self.assertEqual((q.mail_name, q.short_label), ("분기 주목 논문", "2026년 4분기"))
        self.assertEqual(periods.DAILY_MAIL, "일일 새 논문")

    def test_korean_date(self):
        self.assertEqual(periods.korean_date(D(2026, 12, 21)), "12월 21일 (월)")
        self.assertEqual(periods.korean_date(D(2026, 12, 21), weekday=False), "12월 21일")
        for bad in ("yearly-2026-12-21", "daily-2026-12", "../daily-2026-12-21"):
            with self.assertRaises(ValueError):
                periods.parse_id(bad)

    def test_daily(self):
        d = periods.parse_id("daily-2026-12-16")
        self.assertEqual((d.kind, d.send_date, d.start, d.end), ("daily", *[D(2026, 12, 16)] * 3))
        self.assertEqual((d.id, d.mail_name, d.short_label), ("daily-2026-12-16", "일일 새 논문", "12월 16일"))
        cfg = sample_config()
        self.assertNotIn("daily", {p.kind for p in periods.recent(D(2026, 12, 21), cfg, back=6, ahead=1)})   # 정기 메일만


if __name__ == "__main__":
    unittest.main()
