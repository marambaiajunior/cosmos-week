"""Exercita revisão, comparação e publicação sem consultar serviços externos."""
import io
import json
import sys
import tempfile
import unittest
from http.client import HTTPResponse
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError

import compare_editorial_reviews as compare
import fetch_news as news


def article(slug='estudo'):
    return {
        'slug': slug, 'sourceType': 'news', 'cat': 'Astronomia', 'source': 'Observatório',
        'title_pt': f'Observações de um planeta em {slug}',
        'sub_pt': 'O estudo reúne observações feitas com dois telescópios.',
        'highlights_pt': ['A descoberta ainda requer confirmação independente.'],
        'body_pt': '<p>Os astrônomos mediram o período orbital com observações feitas ao longo de um ano.</p>',
        'reviewStatus': 'pending',
    }


def bundle():
    post = article()
    return dict(title=post['title_pt'], summary=post['sub_pt'],
                facts=post['highlights_pt'], body=news.strip_html(post['body_pt']))


def response(data):
    return io.BytesIO(json.dumps(data).encode())


def gemini(data):
    return response({'candidates': [{'content': {'parts': [{'text': json.dumps(data)}]}}]})


def openai(data):
    part = {'type': 'output_text', 'text': json.dumps(data)}
    return response({'status': 'completed', 'model': 'versao-openai',
                     'output': [{'type': 'message', 'content': [part]}]})


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.multiple(
            news, REVIEW_PROVIDER='openai', OPENAI_API_KEY='simulada', GEMINI_API_KEY='simulada',
            GEMINI_MODEL='principal', GEMINI_MODEL_FALLBACKS=['alternativo'],
            GEMINI_BATCH_SIZE=1, GEMINI_RPM_LIMIT=1000, _OPENAI_DISABLED_THIS_RUN=False,
            _GEMINI_DISABLED_THIS_RUN=False, _GEMINI_UNAVAILABLE_MODELS=set(),
            _GEMINI_REVIEW_DEADLINE=None, _GEMINI_CALL_TIMES=[], GEMINI_CACHE={},
        ))
        self.http = self.enterContext(patch('urllib.request.urlopen'))

    def report(self, posts):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        source, dest = root / 'posts.json', root / 'relatorio.json'
        source.write_text(json.dumps(posts), encoding='utf-8')
        with patch.object(news, 'POSTS_JSON', source), patch.object(
            sys, 'argv', ['compare_editorial_reviews.py', '--output', str(dest)]
        ):
            compare.main()
        return json.loads(dest.read_text(encoding='utf-8'))

    def test_review_keeps_tail_short_paragraphs_and_source_for_all_providers(self):
        def echo(req, **kwargs):
            data = json.loads(req.data)
            if 'input' in data:
                return openai(json.loads(data['input']))
            prompt = data['contents'][0]['parts'][0]['text']
            return gemini(json.loads(prompt.split('\n\n')[-1]))

        self.http.side_effect = echo
        source = '<p class="art-source"><a href="https://example.org/paper">Fonte</a></p>'
        body = ''.join(f'<p>O instrumento {i} foi calibrado. ' + 'Os dados foram conferidos. ' * 10 + '</p>'
                       for i in range(1, 11)) + '<p>A incerteza é de 17%.</p>' + source
        for provider, size in [('openai', 1), ('gemini', 1), ('gemini', 2)]:
            with self.subTest(provider=provider, size=size):
                news.REVIEW_PROVIDER, news.GEMINI_BATCH_SIZE = provider, size
                posts = [dict(article(str(i)), body_pt=body) for i in range(size)]
                news.batch_review_all_posts(posts)
                for post in posts:
                    self.assertEqual(post['reviewStatus'], 'success')
                    self.assertIn('A incerteza é de 17%.', post['body_pt'])
                    self.assertEqual(post['body_pt'].count(source), 1)
                    self.assertIn('instrumento 10', post['body_pt'])

    def test_interrupted_openai_body_uses_gemini_or_keeps_article(self):
        for key in ('simulada', ''):
            with self.subTest(key_present=bool(key)):
                news.GEMINI_API_KEY = key
                sock = Mock()
                sock.makefile.return_value = io.BytesIO(b'HTTP/1.1 200 OK\r\nContent-Length: 40\r\n\r\n{')
                broken = HTTPResponse(sock)
                broken.begin()
                self.http.side_effect = [broken, gemini(bundle())]
                post = article()
                news.batch_review_all_posts([post])
                if key:
                    self.assertEqual((post['reviewStatus'], post['reviewProvider']), ('success', 'gemini'))
                else:
                    self.assertEqual(post['reviewStatus'], 'fallback')
                    self.assertEqual(post['body_pt'], article()['body_pt'])

    def test_five_empty_gemini_reviews_are_not_valid_pairs(self):
        self.http.side_effect = lambda req, **kw: openai(bundle()) if 'api.openai.com' in req.full_url else gemini({})
        with self.assertRaises(SystemExit) as stop:
            self.report([article(str(i)) for i in range(5)])
        self.assertNotIn(stop.exception.code, (None, 0))

    def test_report_keeps_actual_models_even_on_cache_hit(self):
        def reply(req, **kwargs):
            if 'api.openai.com' in req.full_url:
                return openai(bundle())
            if '/principal:' in req.full_url:
                raise HTTPError(req.full_url, 404, 'Modelo ausente', {}, io.BytesIO(b'{}'))
            self.assertIn('/alternativo:', req.full_url)
            return gemini(bundle())

        self.http.side_effect = reply
        for _ in range(2):
            report = self.report([article()])
            self.assertEqual(report['modelos']['gemini'], ['alternativo'])
            result = report['materias'][0]
            self.assertEqual(result['gemini']['model'], 'alternativo')
            self.assertEqual(result['openai']['model'], 'versao-openai')

    def test_comparison_uses_portuguese_articles_and_reports_the_input(self):
        self.http.side_effect = lambda req, **kw: openai(bundle()) if 'api.openai.com' in req.full_url else gemini(bundle())
        english = dict(article('en'), body_pt='<p>The scientists are looking for the source of the signal.</p>')
        posts = [english] + [article(str(i)) for i in range(5)]
        report = self.report(posts)
        self.assertEqual([item['slug'] for item in report['materias']], ['0', '1', '2', '3', '4'])
        self.assertEqual(report['materias'][0]['entrada']['body'], bundle()['body'])

    def test_natural_review_rejects_template_openings_without_discarding_original(self):
        news.REVIEW_PROVIDER = 'gemini'
        self.http.return_value = gemini(dict(bundle(), body='Isso importa porque ' + bundle()['body']))
        post = article()
        news.batch_review_all_posts([post])
        self.assertEqual(post['reviewStatus'], 'fallback')
        self.assertEqual(post['body_pt'], article()['body_pt'])

    def test_invalid_review_does_not_replace_or_mark_original_as_reviewed(self):
        news.REVIEW_PROVIDER = 'gemini'
        for bad in [{}, {'title': 'Um título'}, dict(bundle(), facts=7),
                    dict(bundle(), body='   '), dict(bundle(), summary='')]:
            with self.subTest(bad=bad):
                news.GEMINI_CACHE.clear()
                self.http.return_value = gemini(bad)
                post = article()
                news.batch_review_all_posts([post])
                self.assertEqual(post['reviewStatus'], 'fallback')
                self.assertEqual(post['body_pt'], article()['body_pt'])

    def test_incomplete_gemini_generation_cannot_replace_a_long_article(self):
        news.REVIEW_PROVIDER = 'gemini'
        part = {'text': json.dumps(bundle())}
        self.http.return_value = response({'candidates': [{'finishReason': 'MAX_TOKENS',
                                                         'content': {'parts': [part]}}]})
        post = article()
        original = post['body_pt'] * 35
        post['body_pt'] = original
        news.batch_review_all_posts([post])
        self.assertEqual(post['body_pt'], original)
        self.assertEqual(post['reviewStatus'], 'fallback')

    def test_brief_scientific_qualifiers_survive_cleanup(self):
        cleaned = news.strip_formulaic_sentences_pt(article()['body_pt'] + '<p>O sinal pode ser ruído.</p>')
        self.assertIn('O sinal pode ser ruído.', cleaned)
        value = 'Às 12:30, o pulso durou 3,5 ms, dentro da faixa de 2–4 ms.'
        self.assertEqual(news.sanitize_plain_text(value), value)
        self.assertEqual(news.smooth_prose(value), value)

    def test_highlights_are_facts_without_labels_or_repeated_summary(self):
        fact = 'A variação de 3,5 km pode estar dentro da margem de erro.'
        summary = article()['sub_pt']
        facts = ['Ponto central: ' + summary, 'Dado-chave: ' + fact, fact,
                 'Leitura editorial: esta análise ainda aguarda revisão por pares.']
        self.assertEqual(news.build_highlights('Estudo', summary, facts, 'news', 'pt'), [fact])

    def test_no_publishable_translation_keeps_previous_edition(self):
        item = {'source_type': 'news'}
        self.enterContext(patch.dict('os.environ', {'COSMOS_REBUILD_FROM_EXISTING': ''}))
        self.enterContext(patch.object(news, 'load_all_items', return_value=[item]))
        self.enterContext(patch.object(news, 'dedupe_and_rank', return_value=[item]))
        self.enterContext(patch.object(news, 'load_existing_posts_lookup', return_value={}))
        self.enterContext(patch.object(news, 'find_existing_post_for_item', return_value=None))
        self.enterContext(patch.object(news, 'to_post', return_value=dict(article(), ptLanguageStatus='english')))
        self.enterContext(patch.object(news, 'batch_review_all_posts'))
        self.enterContext(patch.object(news, 'repair_english_pt_post', return_value=False))
        with patch.object(news, 'save_posts') as save, patch.object(news, 'write_run_new_slugs') as marker:
            news.main()
        save.assert_not_called()
        marker.assert_called_with([])

    def test_legacy_highlights_lose_labels_without_rewriting_the_story(self):
        post = article()
        post['highlights_pt'] = ['Em foco: O sinal surgiu às 12:30.',
                                 'Detalhe: resultado provisório, ainda sem revisão por pares formal',
                                 'Leitura editorial: veja a fonte.']
        news.repair_formulaic_pt_post(post)
        self.assertEqual(post['highlights_pt'], ['O sinal surgiu às 12:30.'])
        self.assertEqual(post['body_pt'], article()['body_pt'])

    def test_similar_observations_with_distinct_measurements_survive_cleanup(self):
        body = ('<p>Durante a primeira noite de observação, os sensores registraram 3,5 ms de atraso.</p>'
                '<p>Durante a segunda noite de observação, os sensores registraram 4,1 ms de atraso.</p>')
        self.assertEqual(news.strip_formulaic_sentences_pt(body), body)
