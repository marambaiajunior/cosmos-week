"""Run two editions offline against the real archive cap and public indexes."""

import json
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import fetch_news as cw


def article(number):
    published = datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(hours=number)
    return {
        'slug': f'astro-{number}', 'publishedIso': published.isoformat(),
        'source': 'EarthSky', 'sourceType': 'news', 'cat': 'Astronomia',
        'srcUrl': f'https://example.invalid/{number}',
        'title_pt': f'Observação da estrela {number}',
        'title_en': f'Observation of star {number}',
        'body_pt': f'<p>O telescópio mediu a luminosidade da estrela {number}.</p>',
        'body_en': f'<p>The telescope measured the brightness of star {number}.</p>',
    }


class ArchiveRotationTests(unittest.TestCase):
    def test_two_editions_keep_only_the_latest_hundred_stories(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        paths = ('POSTS_JSON', 'POSTS_JS', 'POSTS_INDEX_JSON', 'ARCHIVE_POSTS_JSON',
                 'FEED_XML', 'SITEMAP_XML', 'ROBOTS_TXT', 'LLMS_TXT', 'PREVIEW_DIR',
                 'PREVIEW_EN_DIR', 'RUN_NEW_SLUGS_JSON')
        self.enterContext(patch.multiple(cw, **{
            key: root / getattr(cw, key).relative_to(cw.ROOT) for key in paths
        }))
        self.enterContext(patch.object(cw, 'enrich_posts_media'))
        self.enterContext(patch.object(cw, '_prewarm_image_status'))
        self.enterContext(patch.object(cw, 'repair_broken_images', return_value=False))
        network = self.enterContext(patch('urllib.request.urlopen', side_effect=AssertionError))

        scripts = root / 'scripts'
        scripts.mkdir()
        for name in ('build_archive_index.mjs', 'public_card_fields.json'):
            shutil.copyfile(cw.ROOT / 'scripts' / name, scripts / name)
        cw.ARCHIVE_POSTS_JSON.write_text(
            json.dumps([article(i) for i in range(1, 81)]), encoding='utf-8')

        def read(path):
            return json.loads(path.read_text(encoding='utf-8'))

        def check_edition(incoming, latest, size):
            cw.save_posts([article(i) for i in incoming])
            archive = [f'astro-{i}' for i in range(latest, latest - 100, -1)]
            edition = archive[:size]
            self.assertEqual([p['slug'] for p in read(cw.ARCHIVE_POSTS_JSON)], archive)
            self.assertEqual([p['slug'] for p in read(cw.POSTS_JSON)], edition)
            self.assertEqual([p['slug'] for p in read(cw.POSTS_INDEX_JSON)], edition)
            for folder in (cw.PREVIEW_DIR, cw.PREVIEW_EN_DIR):
                self.assertEqual({p.parent.name for p in folder.glob('*/index.html')}, set(archive))
            subprocess.run(['node', str(scripts / 'build_archive_index.mjs')], cwd=root,
                           check=True, stdout=subprocess.DEVNULL)
            data = cw.POSTS_INDEX_JSON.parent
            self.assertEqual([p['slug'] for p in read(cw.POSTS_INDEX_JSON)], edition)
            self.assertEqual([p['slug'] for p in read(data / 'archive-index.json')], archive)
            compact = read(data / 'archive-compact.json')
            slug = compact['columns'].index('slug')
            self.assertEqual([compact['dictionary'][row[slug]] for row in compact['rows']], archive)

        check_edition(range(81, 101), latest=100, size=20)
        # Seis novas, uma já publicada e uma antiga fora do corte. A vaga
        # desta última deve ser preenchida pela mais recente ainda disponível.
        check_edition([1, 100, 101, 102, 103, 104, 105, 106], latest=106, size=8)
        network.assert_not_called()
