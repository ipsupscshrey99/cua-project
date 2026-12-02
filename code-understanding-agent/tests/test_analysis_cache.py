import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from src.analysis_cache import AnalysisCache


class TestAnalysisCache(unittest.TestCase):
    def test_content_and_context_changes_invalidate_cached_results(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "main.sql"
            source.write_text("SELECT 1;\n", encoding="utf-8")
            with AnalysisCache(root, root / "cache") as cache:
                calls = []

                def compute():
                    calls.append("parsed")
                    return {"facts": [source.read_text(encoding="utf-8")]}

                first, first_hit = cache.get_or_compute(
                    "sql-v1", source, source.read_text(encoding="utf-8"),
                    {"dialect": "ansi"}, compute
                )
                again, again_hit = cache.get_or_compute(
                    "sql-v1", source, source.read_text(encoding="utf-8"),
                    {"dialect": "ansi"}, compute
                )
                changed_context, context_hit = cache.get_or_compute(
                    "sql-v1", source, source.read_text(encoding="utf-8"),
                    {"dialect": "db2"}, compute
                )
                source.write_text("SELECT 2;\n", encoding="utf-8")
                changed_content, content_hit = cache.get_or_compute(
                    "sql-v1", source, source.read_text(encoding="utf-8"),
                    {"dialect": "ansi"}, compute
                )

                self.assertEqual(first, again)
                self.assertEqual(changed_context, first)
                self.assertNotEqual(changed_content, first)
                self.assertEqual(
                    [first_hit, again_hit, context_hit, content_hit],
                    [False, True, False, False],
                )
                self.assertEqual(len(calls), 3)

    def test_concurrent_requests_for_same_file_compute_once(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "module.py"
            source.write_text("def f(): pass\n", encoding="utf-8")
            content = source.read_text(encoding="utf-8")
            with AnalysisCache(root, root / "cache") as cache:
                calls = []
                calls_lock = threading.Lock()

                def compute():
                    with calls_lock:
                        calls.append(1)
                    time.sleep(0.02)
                    return {"symbols": ["f"]}

                def request():
                    return cache.get_or_compute(
                        "symbols-v1", source, content, {}, compute
                    )[0]

                with ThreadPoolExecutor(max_workers=8) as executor:
                    results = list(executor.map(lambda _index: request(), range(16)))

                self.assertEqual(results, [{"symbols": ["f"]}] * 16)
                self.assertEqual(len(calls), 1)
                self.assertEqual(cache.stats()["hits"], 15)
