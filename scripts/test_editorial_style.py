"""Regressões da segunda etapa de curadoria, sem acesso à rede."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import editorial_refine as editor
import fetch_news as cw


class EditorialStyleTests(unittest.TestCase):
    def setUp(self):
        self.summary = 'De onde veio o sinal? O pulso de 2–4 ms ainda precisa de confirmação.'
        self.facts = [
            'Dois radiotelescópios detectaram o pulso na mesma noite.',
            'Uma interferência local ainda pode explicar a detecção.',
        ]
        self.post = {
            'slug': 'pulso', 'source': 'arXiv Astrophysics', 'isPreprint': True,
            'title_pt': 'Radiotelescópios captam um pulso breve',
            'title_en': 'Two telescopes pick up a short radio pulse',
            'sub_pt': self.summary, 'excerpt_pt': self.summary,
            'sub_en': 'The signal still needs confirmation.',
            'highlights_pt': self.facts.copy(),
            'body_pt': '<p>' + ' '.join(self.facts) + '</p>',
            'reviewStatus': 'success',
        }

    def test_reviewed_deck_and_uncertainty_survive_curation(self):
        curated = editor.refresh_post_fields(self.post)
        for field in ('sub', 'sub_pt', 'excerpt', 'excerpt_pt'):
            self.assertEqual(curated[field], self.summary)
        self.assertEqual(curated['body_pt'], self.post['body_pt'])
        self.assertEqual(curated['evidenceKey'], 'preprint')
        self.assertIn('sem revisão por pares', curated['sourceNote_pt'])

    def test_curate_only_new_highlights_without_editorial_templates(self):
        prior = dict(self.post, slug='anterior', highlights_pt=['Em foco: Texto já publicado.'])
        with tempfile.TemporaryDirectory() as directory:
            current = Path(directory) / 'posts.json'
            archive = Path(directory) / 'all_posts.json'
            current.write_text(json.dumps([self.post]), encoding='utf-8')
            archive.write_text(json.dumps([prior]), encoding='utf-8')
            with patch.multiple(cw, POSTS_JSON=current, ARCHIVE_POSTS_JSON=archive), \
                    patch.object(editor, 'load_run_new_slugs', return_value={'pulso'}):
                pool = {p['slug']: p for p in editor.load_candidate_pool()}
        self.assertEqual(pool['anterior']['highlights_pt'], prior['highlights_pt'])
        self.assertEqual(pool['pulso']['highlights_pt'], self.facts)
        self.assertEqual(pool['pulso']['highlights'], self.facts)
        self.assertEqual(pool['pulso']['reviewStatus'], 'success')


class EditionRenewalTests(unittest.TestCase):
    def test_new_day_beats_archive_score_then_score_breaks_ties_in_utc(self):
        def item(slug, timestamp, score):
            return {
                'slug': slug, 'publishedIso': timestamp, 'score': score,
                'source': 'NASA News Releases', 'cat': 'Astronomia', 'storyKind': 'science',
            }

        candidates = [
            item('antiga', '2026-12-26T23:59:00Z', 100),
            item('mais-recente', '2026-12-27T22:00:00Z', 60),
            item('nova', '2026-12-26T23:30:00-03:00', 76),
        ]
        with patch.object(editor, 'TARGET_POST_COUNT', 1):
            selected = editor.choose_posts(candidates)
        self.assertEqual([post['slug'] for post in selected], ['nova'])
