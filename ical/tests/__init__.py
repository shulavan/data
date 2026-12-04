"""テスト実行時は「今日」を固定する（日付依存テストが時間経過で壊れないように）。

実行方法: python -m unittest discover -s tests -t . -v
"""
import os

os.environ.setdefault("EDOGAWA_TODAY", "2026-11-26")
