"""Repeatable, offline lexical-search benchmark using only synthetic records."""
import argparse
import os
from pathlib import Path
import statistics
import tempfile
import time
from unittest.mock import patch

from knowledge import KnowledgeBase


def benchmark(sizes: list[int], runs: int) -> None:
    # Never point this benchmark at the real database or an external embedder.
    with patch.dict(os.environ, {"SCHOLARSHIP_EMBEDDINGS_PROVIDER": "off"}), tempfile.TemporaryDirectory() as folder:
        kb = KnowledgeBase(Path(folder) / "benchmark.sqlite3")
        document = (
            "يحتاج الطالب السوري الى وثائق الجامعة وترجمة الشهادة الدراسية والتسجيل في المنحة قبل الموعد. "
            "تفاصيل الدراسة والسكن والتأشيرة والتكاليف. "
        ) * 6
        current = 0
        for size in sorted(set(sizes)):
            with kb._connect() as conn:
                for i in range(current, size):
                    kb._insert(conn, f"Synthetic conversation {i}", "italy", "community",
                               f"{document}سجل {i}", None, "2026-01-01", "community_report")
            current = size
            query = "وثائق المنحة والسكن"
            kb.search(query, country="italy", kind="community", limit=6)
            elapsed = []
            for _ in range(runs):
                start = time.perf_counter()
                hits = kb.search(query, country="italy", kind="community", limit=6)
                elapsed.append((time.perf_counter() - start) * 1000)
                if len(hits) != min(6, size):
                    raise RuntimeError("Benchmark returned fewer results than expected")
            print(f"{size:,} synthetic records | median {statistics.median(elapsed):.1f} ms | max {max(elapsed):.1f} ms")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sizes", type=int, nargs="+", default=[1000, 10000])
    parser.add_argument("--runs", type=int, default=7)
    args = parser.parse_args()
    if args.runs < 1 or any(size < 1 for size in args.sizes):
        parser.error("sizes and runs must be positive")
    benchmark(args.sizes, args.runs)
