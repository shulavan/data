import os
import unittest


class FreezeGuard(unittest.TestCase):
    def test_today_is_frozen(self):
        """`-t .` 付きで実行しないと日付固定が効かず、日付依存テストが時間経過で失敗する。"""
        self.assertEqual(os.environ.get("EDOGAWA_TODAY"), "2026-11-26",
                         "実行コマンドは: python -m unittest discover -s tests -t . -v")
        import edogawa_ical as app
        self.assertEqual(app.TODAY.isoformat(), "2026-11-26")


if __name__ == "__main__":
    unittest.main()
