"""Load the reviewed, packaged public summaries; this never connects to the web."""
import json
from pathlib import Path


def load_packaged_snapshots(kb):
    path = Path(__file__).resolve().with_name('public_sources.json')
    items = json.loads(path.read_text(encoding='utf-8-sig'))
    count = 0
    for item in items:
        count += kb.import_public_snapshot(item['text'], item['title'], item['country'], item['url'], item['checked_at'])
    return count


if __name__ == '__main__':
    from config import load_env
    from knowledge import KnowledgeBase
    load_env()
    print(f'New public snapshot records: {load_packaged_snapshots(KnowledgeBase())}')
