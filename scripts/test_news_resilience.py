"""Regression cases based on the failed GitHub Actions run; no network or API key."""
import contextlib
import io
import json
import tempfile
import unittest
import copy
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

import fetch_news as cw


def http_error(code, message, details=None):
    body = json.dumps({'error': {'message': message, 'details': details or []}}).encode()
    return HTTPError('https://example.invalid/model', code, 'test error', {}, io.BytesIO(body))


def success():
    return io.BytesIO(json.dumps({'candidates': [{'content': {'parts': [{'text': '{"ok": true}'}]}}]}).encode())


class EditorialProviderTests(unittest.TestCase):
    article = {
        'title': 'Um resultado científico revisado',
        'summary': 'O estudo descreve um resultado preliminar.',
        'facts': ['O resultado precisa de confirmação.'],
        'body': 'O estudo descreve um resultado preliminar que ainda precisa de confirmação independente.',
    }

    def setUp(self):
        settings = patch.multiple(
            cw, create=True, REVIEW_PROVIDER='openai', OPENAI_API_KEY='openai-test-key',
            GEMINI_API_KEY='', _OPENAI_DISABLED_THIS_RUN=False, _GEMINI_REVIEW_DEADLINE=None,
        )
        settings.start()
        self.addCleanup(settings.stop)

    def review(self, **options):
        article = self.article
        return cw.review_portuguese_content(
            'Título original', article['summary'], article['facts'], article['body'], **options,
        )

    def test_openai_can_review_without_a_gemini_key(self):
        response = {'status': 'completed', 'output': [{'type': 'message', 'content': [
            {'type': 'output_text', 'text': json.dumps(self.article)},
        ]}]}
        with patch('urllib.request.urlopen', return_value=io.BytesIO(json.dumps(response).encode())) as request:
            reviewed = self.review()

        self.assertEqual(reviewed['status'], 'success')
        self.assertEqual(reviewed['provider'], 'openai')
        self.assertEqual(reviewed['title'], self.article['title'])
        sent = request.call_args.args[0]
        self.assertEqual(sent.full_url, 'https://api.openai.com/v1/responses')
        self.assertEqual(sent.get_header('Authorization'), 'Bearer openai-test-key')
        payload = json.loads(sent.data)
        self.assertFalse(payload['store'])
        self.assertTrue(payload['text']['format']['strict'])

    def test_openai_failure_falls_back_to_gemini_but_comparison_keeps_results_separate(self):
        with patch.object(cw, 'GEMINI_API_KEY', 'gemini-test-key'), \
                patch.object(cw, 'call_gemini_json', return_value=self.article) as gemini, \
                patch('urllib.request.urlopen', side_effect=http_error(429, 'Quota exceeded')) as request:
            comparison = self.review(provider='openai')
            published = self.review()

        self.assertEqual((comparison['status'], comparison['provider']), ('fallback', 'openai'))
        self.assertEqual((published['status'], published['provider']), ('success', 'gemini'))
        gemini.assert_called_once()
        request.assert_called_once()

    def test_daily_review_applies_openai_without_gemini(self):
        article = {'slug': 'nova-materia', 'title_pt': 'Título original',
                   'sub_pt': self.article['summary'], 'body_pt': self.article['body'],
                   'sourceType': 'news', 'geminiModel': ''}
        with patch.object(cw, 'call_openai_review', return_value=self.article):
            cw.batch_review_all_posts([article])

        self.assertEqual(article['reviewStatus'], 'success')
        self.assertEqual(article['reviewProvider'], 'openai')
        self.assertEqual(article['title_pt'], self.article['title'])
        self.assertFalse(article['geminiReviewed'])


class GeminiRegressionTests(unittest.TestCase):
    def setUp(self):
        cw.GEMINI_CACHE.clear()
        cw._GEMINI_CALL_TIMES.clear()
        cw._GEMINI_UNAVAILABLE_MODELS.clear()
        self.settings = patch.multiple(cw, GEMINI_API_KEY='test-key-never-log',
            GEMINI_MODEL='primary', GEMINI_MODEL_FALLBACKS=['alternate'],
            GEMINI_RPM_LIMIT=1000, GEMINI_RETRY_ON_429=1,
            GEMINI_RETRY_TRANSIENT=1, GEMINI_DISABLE_AFTER_CONSECUTIVE_503=2,
            _GEMINI_DISABLED_THIS_RUN=False, _GEMINI_CONSECUTIVE_503=0,
            _GEMINI_REVIEW_DEADLINE=None)
        self.settings.start()
        self.addCleanup(self.settings.stop)

    def test_depleted_credits_stop_after_one_request_without_sleep(self):
        output = io.StringIO()
        with patch('urllib.request.urlopen', side_effect=http_error(429, 'Your prepayment credits are depleted.')) as request, patch('time.sleep') as sleep, contextlib.redirect_stdout(output):
            for number in range(34):
                self.assertIsNone(cw.call_gemini_json(str(number), 'article'))
        self.assertEqual(request.call_count, 1)
        sleep.assert_not_called()
        self.assertNotIn(cw.GEMINI_API_KEY, output.getvalue())

    def test_retired_primary_allows_configured_alternate(self):
        with patch('urllib.request.urlopen', side_effect=[http_error(404, 'Model no longer available'), success()]) as request:
            self.assertEqual(cw.call_gemini_json('one', 'article'), {'ok': True})
        self.assertEqual(request.call_count, 2)
        self.assertFalse(cw._GEMINI_DISABLED_THIS_RUN)
        self.assertEqual(cw._gemini_models(), ['alternate'])
        for call in request.call_args_list:
            req = call.args[0]
            self.assertNotIn(cw.GEMINI_API_KEY, req.full_url)
            self.assertEqual(req.get_header('X-goog-api-key'), cw.GEMINI_API_KEY)

    def test_transient_429_retries_once_and_recovers(self):
        with patch('urllib.request.urlopen', side_effect=[http_error(429, 'Rate limit'), success()]) as request, patch('time.sleep') as sleep:
            self.assertEqual(cw.call_gemini_json('one', 'article'), {'ok': True})
        self.assertEqual(request.call_count, 2)
        sleep.assert_called_once()

    def test_persistent_429_does_not_cycle_models_or_articles(self):
        with patch('urllib.request.urlopen', side_effect=lambda *a, **k: (_ for _ in ()).throw(http_error(429, 'Rate limit'))) as request, patch('time.sleep'):
            for number in range(34):
                self.assertIsNone(cw.call_gemini_json(str(number), 'article'))
        self.assertEqual(request.call_count, 2)

    def test_daily_quota_stops_without_retry(self):
        details = [{'violations': [{'quotaId': 'GenerateRequestsPerDay', 'quotaValue': '20'}]}]
        with patch('urllib.request.urlopen', side_effect=http_error(429, 'Quota exceeded', details)) as request, patch('time.sleep') as sleep:
            self.assertIsNone(cw.call_gemini_json('one', 'article'))
        self.assertEqual(request.call_count, 1)
        sleep.assert_not_called()

    def test_access_denied_stops_without_trying_other_models(self):
        with patch('urllib.request.urlopen', side_effect=http_error(403, 'Denied')) as request:
            self.assertIsNone(cw.call_gemini_json('one', 'article'))
            self.assertIsNone(cw.call_gemini_json('two', 'article'))
        self.assertEqual(request.call_count, 1)

    def test_retry_respects_remaining_review_budget(self):
        with patch.object(cw, '_GEMINI_REVIEW_DEADLINE', 105), patch('time.monotonic', return_value=100), patch('urllib.request.urlopen', side_effect=http_error(429, 'Rate limit')) as request, patch('time.sleep') as sleep:
            self.assertIsNone(cw.call_gemini_json('one', 'article'))
        self.assertEqual(request.call_count, 1)
        sleep.assert_not_called()

    def test_503_breaker_stops_repeated_review_calls(self):
        with patch('urllib.request.urlopen', side_effect=lambda *a, **k: (_ for _ in ()).throw(http_error(503, 'Unavailable'))) as request, patch('time.sleep'):
            for number in range(5):
                self.assertIsNone(cw.call_gemini_json(str(number), 'article'))
        self.assertEqual(request.call_count, 2)


class PreservationTests(unittest.TestCase):
    def test_duplicate_truncated_paragraph_keeps_complete_version(self):
        # Rodada 434 (18/12/2026): matéria com resumo truncado e o mesmo
        # parágrafo completo em seguida derrubou a validação pré-coleta,
        # porque o reparo mantinha a versão cortada. Entre
        # quase-duplicados tem que ficar o parágrafo completo.
        truncated = ('Termo de cooperação entre Prefeitura de São Paulo, Ipen e '
                     'Cietec viabilizará o projeto que pretende transformar a '
                     'capital em campo de provas para.')
        complete = truncated[:-1] + ' soluções inovadoras.'
        body = f'<p>{truncated}</p><p>{complete}</p>'
        self.assertEqual(cw.strip_formulaic_sentences_pt(body),
                         f'<p>{complete}</p>')
        post = {'body_pt': body, 'body_en': '', 'sub_pt': truncated,
                'excerpt_pt': complete, 'highlights_pt': []}
        self.assertTrue(cw.repair_formulaic_pt_post(post))
        self.assertEqual(post['body_pt'], f'<p>{complete}</p>')

    def test_offline_generation_keeps_bilingual_articles_and_shared_styles(self):
        from validate_site import PageParser
        from xml.etree import ElementTree
        # Preservação se prova com matéria já limpa: pegar os 2 primeiros
        # do posts.json fazia o teste depender da pauta do dia e quebrar
        # quando uma matéria reparável entrava no topo (rodada 434).
        candidates = json.loads(cw.POSTS_JSON.read_text(encoding='utf-8'))
        original = []
        for post in candidates:
            probe = copy.deepcopy(post)
            cw.repair_formulaic_pt_post(probe)
            if (probe.get('body_pt') == post.get('body_pt')
                    and probe.get('body_en') == post.get('body_en')):
                original.append(post)
            if len(original) == 2:
                break
        self.assertEqual(len(original), 2)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            replacements = {
                'POSTS_JSON': root / 'posts.json', 'POSTS_JS': root / 'posts.js',
                'POSTS_INDEX_JSON': root / 'assets/data/posts-index.json',
                'ARCHIVE_POSTS_JSON': root / 'all_posts.json',
                'FEED_XML': root / 'feed.xml', 'SITEMAP_XML': root / 'sitemap.xml',
                'ROBOTS_TXT': root / 'robots.txt', 'LLMS_TXT': root / 'llms.txt',
                'PREVIEW_DIR': root / 'noticia', 'PREVIEW_EN_DIR': root / 'en/news',
                'RUN_NEW_SLUGS_JSON': root / '.cosmos-new-slugs.json',
            }
            with patch.multiple(cw, **replacements), patch.object(cw, 'enrich_posts_media'), patch.object(cw, 'repair_broken_images', return_value=False), patch.object(cw, '_prewarm_image_status'), patch('urllib.request.urlopen', side_effect=AssertionError('Unexpected network request')) as network:
                cw.save_posts([cw.mark_preserve_content(copy.deepcopy(post)) for post in original])
            network.assert_not_called()
            generated = json.loads((root / 'posts.json').read_text(encoding='utf-8'))
            self.assertEqual([p['slug'] for p in generated], [p['slug'] for p in original])
            for post, before in zip(generated, original):
                for language, prefix in [('pt', 'noticia'), ('en', 'en/news')]:
                    self.assertEqual(post[f'body_{language}'], before[f'body_{language}'])
                    raw = (root / prefix / post['slug'] / 'index.html').read_text(encoding='utf-8')
                    parser = PageParser()
                    parser.feed(raw)
                    css = [ref for ref in parser.refs if '/assets/css/article-base-' in ref]
                    self.assertEqual(len(css), 1)
                    self.assertTrue((cw.ROOT / css[0].lstrip('/')).is_file())
                    for schema in parser.json_ld:
                        json.loads(schema)
            ElementTree.parse(root / 'feed.xml')
            ElementTree.parse(root / 'sitemap.xml')

    def test_edition_stays_inside_archive_when_ranking_picks_old_post(self):
        # Regressão da rodada 428 (17/12/2026): o ranking selecionou
        # matérias antigas de score alto, fora do corte das 100 mais
        # recentes do acervo. Elas entravam em posts.json sem página
        # estática e a validação derrubava a coleta inteira.
        original = json.loads(cw.POSTS_JSON.read_text(encoding='utf-8'))[:2]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            replacements = {
                'POSTS_JSON': root / 'posts.json', 'POSTS_JS': root / 'posts.js',
                'POSTS_INDEX_JSON': root / 'assets/data/posts-index.json',
                'ARCHIVE_POSTS_JSON': root / 'all_posts.json',
                'FEED_XML': root / 'feed.xml', 'SITEMAP_XML': root / 'sitemap.xml',
                'ROBOTS_TXT': root / 'robots.txt', 'LLMS_TXT': root / 'llms.txt',
                'PREVIEW_DIR': root / 'noticia', 'PREVIEW_EN_DIR': root / 'en/news',
                'RUN_NEW_SLUGS_JSON': root / '.cosmos-new-slugs.json',
                'MAX_ARCHIVE_POSTS': 2,
            }
            archive_seed = [cw.mark_preserve_content(copy.deepcopy(post)) for post in original]
            (root / 'all_posts.json').write_text(
                json.dumps(archive_seed, ensure_ascii=False), encoding='utf-8')
            old_post = cw.mark_preserve_content(copy.deepcopy(original[0]))
            old_post['slug'] = 'materia-antiga-score-alto'
            old_post['publishedIso'] = '2026-01-01T00:00:00+00:00'
            edition = [cw.mark_preserve_content(copy.deepcopy(original[0])), old_post]
            with patch.multiple(cw, **replacements), patch.object(cw, 'enrich_posts_media'), patch.object(cw, 'repair_broken_images', return_value=False), patch.object(cw, '_prewarm_image_status'), patch('urllib.request.urlopen', side_effect=AssertionError('Unexpected network request')):
                cw.save_posts(edition)
            generated = json.loads((root / 'posts.json').read_text(encoding='utf-8'))
            archive = json.loads((root / 'all_posts.json').read_text(encoding='utf-8'))
            archive_slugs = {post['slug'] for post in archive}
            self.assertNotIn('materia-antiga-score-alto', [p['slug'] for p in generated])
            self.assertTrue({p['slug'] for p in generated} <= archive_slugs)
            # Vaga preenchida com a outra matéria do acervo.
            self.assertEqual(len(generated), 2)
            for post in generated:
                self.assertTrue((root / 'noticia' / post['slug'] / 'index.html').is_file())
                self.assertTrue((root / 'en/news' / post['slug'] / 'index.html').is_file())

    def test_pruned_archive_post_does_not_leave_stale_related_links(self):
        # Regressão da rodada 435 (19/12/2026): matérias novas empurraram
        # as antigas para fora do acervo de 100, a poda apagou as páginas
        # delas, mas páginas sobreviventes guardaram links de "Leitura
        # relacionada" para as podadas e a validação reprovou a rodada
        # com 18 links ausentes (9 slugs em PT e EN).
        candidates = json.loads(cw.POSTS_JSON.read_text(encoding='utf-8'))
        original = []
        for post in candidates:
            probe = copy.deepcopy(post)
            cw.repair_formulaic_pt_post(probe)
            if (probe.get('body_pt') == post.get('body_pt')
                    and probe.get('body_en') == post.get('body_en')):
                original.append(post)
            if len(original) == 2:
                break
        self.assertEqual(len(original), 2)
        survivor = cw.mark_preserve_content(copy.deepcopy(original[0]))
        survivor['publishedIso'] = '2026-12-18T00:00:00+00:00'
        dropped = cw.mark_preserve_content(copy.deepcopy(original[1]))
        dropped['publishedIso'] = '2026-12-08T00:00:00+00:00'
        newcomer = cw.mark_preserve_content(copy.deepcopy(original[1]))
        newcomer['slug'] = 'materia-nova-do-dia'
        newcomer['publishedIso'] = '2026-12-19T00:00:00+00:00'
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            replacements = {
                'POSTS_JSON': root / 'posts.json', 'POSTS_JS': root / 'posts.js',
                'POSTS_INDEX_JSON': root / 'assets/data/posts-index.json',
                'ARCHIVE_POSTS_JSON': root / 'all_posts.json',
                'FEED_XML': root / 'feed.xml', 'SITEMAP_XML': root / 'sitemap.xml',
                'ROBOTS_TXT': root / 'robots.txt', 'LLMS_TXT': root / 'llms.txt',
                'PREVIEW_DIR': root / 'noticia', 'PREVIEW_EN_DIR': root / 'en/news',
                'RUN_NEW_SLUGS_JSON': root / '.cosmos-new-slugs.json',
                'MAX_ARCHIVE_POSTS': 2,
            }
            (root / 'all_posts.json').write_text(
                json.dumps([survivor, dropped], ensure_ascii=False), encoding='utf-8')
            # Página da sobrevivente como saiu na rodada anterior, com a
            # matéria que vai ser podada na leitura relacionada.
            for lang, prefix in [('pt', 'noticia'), ('en', 'en/news')]:
                page = root / prefix / survivor['slug'] / 'index.html'
                page.parent.mkdir(parents=True, exist_ok=True)
                page.write_text(
                    cw.render_static_article_page(survivor, lang, [dropped]),
                    encoding='utf-8')
                self.assertIn(f"/{prefix}/{dropped['slug']}/", page.read_text(encoding='utf-8'))
                dropped_page = root / prefix / dropped['slug'] / 'index.html'
                dropped_page.parent.mkdir(parents=True, exist_ok=True)
                dropped_page.write_text(
                    cw.render_static_article_page(dropped, lang, [survivor]),
                    encoding='utf-8')
            with patch.multiple(cw, **replacements), patch.object(cw, 'enrich_posts_media'), patch.object(cw, 'repair_broken_images', return_value=False), patch.object(cw, '_prewarm_image_status'), patch('urllib.request.urlopen', side_effect=AssertionError('Unexpected network request')):
                cw.save_posts([copy.deepcopy(newcomer), copy.deepcopy(survivor)])
            archive = json.loads((root / 'all_posts.json').read_text(encoding='utf-8'))
            self.assertEqual({p['slug'] for p in archive},
                             {newcomer['slug'], survivor['slug']})
            for prefix in ('noticia', 'en/news'):
                # A podada sai do ar e nenhum link para ela sobra na
                # página sobrevivente reconstruída.
                self.assertFalse((root / prefix / dropped['slug']).exists())
                survivor_page = (root / prefix / survivor['slug'] / 'index.html').read_text(encoding='utf-8')
                self.assertNotIn(f"/{prefix}/{dropped['slug']}/", survivor_page)
                self.assertTrue((root / prefix / newcomer['slug'] / 'index.html').is_file())

    def test_pruned_post_does_not_leave_links_in_shell_pages(self):
        # Regressão das rodadas #441 e #443 (21 e 22/12/2026): a poda
        # apagou 17 matérias e as páginas principais (arquivo, sobre,
        # padrões e equivalentes EN) seguiram com listas estáticas
        # linkando para elas, porque o refresh dessas páginas era um
        # passo manual fora do workflow. Validação: 34 links ausentes.
        candidates = json.loads(cw.POSTS_JSON.read_text(encoding='utf-8'))
        original = []
        for post in candidates:
            probe = copy.deepcopy(post)
            cw.repair_formulaic_pt_post(probe)
            if (probe.get('body_pt') == post.get('body_pt')
                    and probe.get('body_en') == post.get('body_en')):
                original.append(post)
            if len(original) == 2:
                break
        self.assertEqual(len(original), 2)
        survivor = cw.mark_preserve_content(copy.deepcopy(original[0]))
        survivor['publishedIso'] = '2026-12-21T00:00:00+00:00'
        dropped = cw.mark_preserve_content(copy.deepcopy(original[1]))
        dropped['publishedIso'] = '2026-12-01T00:00:00+00:00'
        newcomer = cw.mark_preserve_content(copy.deepcopy(original[1]))
        newcomer['slug'] = 'materia-nova-do-dia'
        newcomer['publishedIso'] = '2026-12-22T00:00:00+00:00'
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            replacements = {
                'POSTS_JSON': root / 'posts.json', 'POSTS_JS': root / 'posts.js',
                'POSTS_INDEX_JSON': root / 'assets/data/posts-index.json',
                'ARCHIVE_POSTS_JSON': root / 'all_posts.json',
                'FEED_XML': root / 'feed.xml', 'SITEMAP_XML': root / 'sitemap.xml',
                'ROBOTS_TXT': root / 'robots.txt', 'LLMS_TXT': root / 'llms.txt',
                'PREVIEW_DIR': root / 'noticia', 'PREVIEW_EN_DIR': root / 'en/news',
                'RUN_NEW_SLUGS_JSON': root / '.cosmos-new-slugs.json',
                'MAX_ARCHIVE_POSTS': 2,
            }
            (root / 'all_posts.json').write_text(
                json.dumps([survivor, dropped], ensure_ascii=False), encoding='utf-8')
            for lang, prefix in [('pt', 'noticia'), ('en', 'en/news')]:
                for post in (survivor, dropped):
                    page = root / prefix / post['slug'] / 'index.html'
                    page.parent.mkdir(parents=True, exist_ok=True)
                    page.write_text(
                        cw.render_static_article_page(post, lang, []),
                        encoding='utf-8')
            # Páginas principais como estavam antes da poda, com a
            # matéria que vai sair nas listas estáticas.
            shell = {
                'arquivo/index.html': (
                    f'<a class="trend-item" href="https://www.cosmosweek.com/noticia/{dropped["slug"]}/">'
                    '<div class="trend-num">1</div><div>'
                    '<div class="trend-title">Antiga</div>'
                    '<div class="trend-meta">x</div></div></a>'),
                'sobre/index.html': (
                    f'<a href="https://www.cosmosweek.com/noticia/{dropped["slug"]}/">antiga</a>'),
                'en/archive/index.html': (
                    f'<a class="sidebar-story-item" href="https://www.cosmosweek.com/en/news/{dropped["slug"]}/">'
                    '<div class="sidebar-story-kicker">x</div>'
                    '<div class="sidebar-story-title">Old</div>'
                    '<div class="sidebar-story-meta">y</div></a>'),
                'en/about/index.html': (
                    f'<a href="/en/news/{dropped["slug"]}/">old</a>'),
            }
            for relative, body in shell.items():
                page = root / relative
                page.parent.mkdir(parents=True, exist_ok=True)
                page.write_text(f'<html><body>{body}</body></html>', encoding='utf-8')
            with patch.multiple(cw, **replacements), patch.object(cw, 'enrich_posts_media'), patch.object(cw, 'repair_broken_images', return_value=False), patch.object(cw, '_prewarm_image_status'), patch('urllib.request.urlopen', side_effect=AssertionError('Unexpected network request')):
                cw.save_posts([copy.deepcopy(newcomer), copy.deepcopy(survivor)])
            for prefix in ('noticia', 'en/news'):
                self.assertFalse((root / prefix / dropped['slug']).exists())
            for relative in shell:
                text = (root / relative).read_text(encoding='utf-8')
                self.assertNotIn(dropped['slug'], text, relative)

    def test_feed_outage_preserves_existing_edition(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'posts.json'
            original = '[{"slug":"existing","title":"Preserved article"}]'
            path.write_text(original)
            with patch.object(cw, 'POSTS_JSON', path), patch.object(cw, 'load_all_items', return_value=[]), patch.object(cw, 'dedupe_and_rank', return_value=[]), patch.object(cw, 'write_run_new_slugs') as marker, patch.object(cw, 'save_posts') as save, patch.dict('os.environ', {'COSMOS_REBUILD_FROM_EXISTING': ''}):
                cw.main()
            self.assertEqual(path.read_text(), original)
            save.assert_not_called()
            marker.assert_called_once_with([])

    def test_public_cards_preserve_bilingual_text_and_links(self):
        posts = json.loads(cw.POSTS_JSON.read_text(encoding='utf-8'))
        cards = cw.summary_index_posts(posts)
        self.assertEqual(len(cards), len(posts))
        for original, card in zip(posts, cards):
            for field in ['title', 'excerpt', 'read', 'date', 'keywords']:
                for language in ['pt', 'en']:
                    key = f'{field}_{language}'
                    self.assertEqual(card.get(key, card.get(field)), original.get(key, original.get(field)))
            self.assertEqual(card['shareUrl_pt'], original['shareUrl_pt'])
            self.assertEqual(card['shareUrl_en'], original['shareUrl_en'])
            self.assertFalse({'body', 'body_pt', 'body_en', 'inline_images'} & card.keys())


class TranslateCircuitBreakerTests(unittest.TestCase):
    def test_repeated_failures_pause_translation_without_sleep(self):
        # Rodada 430 (17/12/2026): endpoint gtx em 429 + 3 tentativas com
        # esperas por texto estouraram o timeout de 40 min do job.
        cw.TRANSLATION_CACHE.clear()
        with patch.multiple(cw, _TRANSLATE_FAILURES=0, _TRANSLATE_DISABLED_UNTIL=0.0), \
             patch.object(cw, 'fetch', side_effect=RuntimeError('HTTP 429')) as request, \
             patch('time.sleep') as sleep, contextlib.redirect_stdout(io.StringIO()):
            for number in range(30):
                text = f'Astronomers found a distant galaxy number {number}.'
                self.assertEqual(cw.translate_text(text, 'pt'), text)
        self.assertEqual(request.call_count, cw.TRANSLATE_FAILURE_LIMIT)
        sleep.assert_not_called()


class PageFailureCacheTests(unittest.TestCase):
    def test_page_failure_is_cached_within_run(self):
        # Sem cache da falha, imagens inline, vídeo e áudio buscavam de novo
        # a mesma página morta, até 20 segundos por tentativa.
        cw.PAGE_CACHE.clear()
        self.addCleanup(cw.PAGE_CACHE.clear)
        with patch('urllib.request.urlopen', side_effect=OSError('timeout')) as request:
            for _ in range(3):
                self.assertEqual(cw.fetch_page_html('https://example.invalid/story'), '')
        self.assertEqual(request.call_count, 1)


if __name__ == '__main__':
    unittest.main()


class AiVisibilityTests(unittest.TestCase):
    def test_robots_allows_ai_crawlers(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / 'robots.txt'
            with patch.object(cw, 'ROBOTS_TXT', target):
                cw.build_robots()
            text = target.read_text(encoding='utf-8')
        for bot in ['GPTBot', 'OAI-SearchBot', 'ChatGPT-User', 'ClaudeBot',
                    'PerplexityBot', 'Google-Extended', 'CCBot']:
            self.assertIn(f'User-agent: {bot}\nAllow: /', text)
        self.assertIn('Sitemap: https://www.cosmosweek.com/sitemap.xml', text)

    def test_llms_txt_lists_stories_and_sitemap(self):
        post = {'slug': 'teste', 'title_pt': 'Matéria teste', 'excerpt_pt': 'Resumo.',
                'title_en': 'Test story', 'excerpt_en': 'Summary.',
                'publishedIso': '2026-12-17T00:00:00+00:00'}
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / 'llms.txt'
            with patch.object(cw, 'LLMS_TXT', target):
                cw.build_llms_txt([post])
            text = target.read_text(encoding='utf-8')
        self.assertIn('/noticia/teste/', text)
        self.assertIn('/en/news/teste/', text)
        self.assertIn('sitemap.xml', text)
        self.assertIn('/dados/', text)

    def test_article_faq_and_related_rendered_in_html(self):
        base = {'slug': 'a', 'cat': 'Astronomia', 'sourceType': 'agency',
                'source': 'NASA', 'srcUrl': 'https://www.nasa.gov/x',
                'title_pt': 'Título A', 'excerpt_pt': 'Resumo A.',
                'body_pt': '<p>Corpo.</p>', 'publishedIso': '2026-12-17T00:00:00+00:00',
                'sourceTypeLabel_pt': 'Fonte institucional',
                'evidenceLabel_pt': 'Resultado publicado'}
        other = dict(base, slug='b', title_pt='Título B')
        faq = cw.article_faq(base, 'pt', 'Título A', 'Resumo A.', 'NASA', base['srcUrl'])
        self.assertEqual(len(faq), 3)
        self.assertIn('NASA', faq[1]['answer'])
        related = cw.related_posts_for(base, [base, other])
        self.assertEqual([p['slug'] for p in related], ['b'])
        page = cw.render_static_article_page(base, 'pt', related)
        self.assertIn('FAQPage', page)
        self.assertIn('Perguntas frequentes', page)
        self.assertIn('/noticia/b/', page)


class IndexableInventoryTests(unittest.TestCase):
    """Correção AdSense 22/12/2026: inventário indexável enxuto."""

    def post(self, slug, cat, source, day):
        return {'slug': slug, 'cat': cat, 'source': source,
                'publishedIso': f'2026-12-{day:02d}T00:00:00+00:00',
                'title_pt': slug, 'excerpt_pt': 'Resumo.',
                'title_en': slug, 'excerpt_en': 'Summary.',
                'body_pt': '<p>Corpo.</p>', 'body_en': '<p>Body.</p>'}

    def test_selection_requires_niche_category_and_space_source(self):
        posts = [
            self.post('pulsar', 'Astrofísica', 'Phys. org Space', 21),
            self.post('proteina', 'Física', 'Phys. org Physics', 21),
            self.post('exposicao', 'Astronomia', 'Agência FAPESP', 20),
            self.post('droga', 'Biologia', 'NIH News Releases', 19),
            self.post('galaxia', 'Cosmologia', 'arXiv Cosmology', 18),
        ]
        self.assertEqual(cw.indexable_post_slugs(posts), {'pulsar', 'galaxia'})

    def test_selection_caps_at_40_most_recent(self):
        posts = [self.post(f'p{i}', 'Astronomia', 'Universe Today', 1 + i % 28)
                 for i in range(60)]
        for i, post in enumerate(posts):
            post['publishedIso'] = f'2026-11-{(i % 28) + 1:02d}T{i:02d}:00:00+00:00'
        self.assertEqual(len(cw.indexable_post_slugs(posts)), 40)

    def test_en_page_always_noindex_pt_follows_selection(self):
        post = self.post('pulsar', 'Astrofísica', 'Phys. org Space', 21)
        pt = cw.render_static_article_page(post, 'pt', [], indexable=True)
        en = cw.render_static_article_page(post, 'en', [], indexable=True)
        fora = cw.render_static_article_page(post, 'pt', [], indexable=False)
        self.assertIn('<meta name="robots" content="index,follow', pt)
        self.assertIn('<meta name="robots" content="noindex,follow">', en)
        self.assertIn('<meta name="robots" content="noindex,follow">', fora)

    def test_sitemap_only_indexable_pt_and_static(self):
        posts = [
            self.post('pulsar', 'Astrofísica', 'Phys. org Space', 21),
            self.post('proteina', 'Física', 'Phys. org Physics', 21),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / 'sitemap.xml'
            with patch.object(cw, 'SITEMAP_XML', target):
                cw.build_sitemap(posts, posts)
            text = target.read_text(encoding='utf-8')
        self.assertIn('/noticia/pulsar/', text)
        self.assertNotIn('/noticia/proteina/', text)
        self.assertNotIn('/en/news/', text)
        self.assertNotIn('?lang=', text)
        self.assertIn('/guias/', text)
