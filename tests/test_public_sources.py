import tempfile
import unittest
from pathlib import Path

from knowledge import KnowledgeBase
from public_sources import load_packaged_snapshots


class PublicSourceTests(unittest.TestCase):
    def test_packaged_snapshots(self):
        with tempfile.TemporaryDirectory() as tmp:
            kb = KnowledgeBase(Path(tmp) / 'sources.sqlite3')
            self.assertEqual(load_packaged_snapshots(kb), 8)
            self.assertEqual(load_packaged_snapshots(kb), 0)
            for country in ('italy', 'hungary', 'romania', 'uk'):
                rows = kb.search('منح scholarship', country, 'official', 12)
                self.assertTrue(any(r['verification'] == 'official_snapshot' and r['date'] == '2026-12-20' and r['url'].startswith('https://') for r in rows), country)


if __name__ == '__main__':
    unittest.main()
