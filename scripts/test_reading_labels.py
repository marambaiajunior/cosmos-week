"""Metadados de leitura não fazem parte do texto editorial."""
import unittest
from unittest.mock import patch

import fetch_news as cw


class ReadingLabelTests(unittest.TestCase):
    header = 'Preparations for Next Moonwalk Simulations Underway (and Underwater)'
    header_pt = 'Preparativos para as próximas simulações de Moonwalk em andamento (e subaquáticas)'
    fact = 'The three drones will explore the terrain near the lunar south pole.'
    fact_pt = 'Os três drones vão explorar a região do polo sul da Lua.'
    source = cw.SourceConfig('NASA', 'https://example.org', 'rss', 'news', 1)

    def test_feed_discards_header_and_figure_before_translation(self):
        rss = f"""<rss xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel>
          <item><title>MoonFall</title><link>https://example.org/news</link>
          <description>5 min read {self.header} {self.fact}</description>
          <content:encoded><![CDATA[<span>5&nbsp;min read</span><h2>{self.header}</h2>
          <figure><figcaption>Artist's concept.</figcaption></figure>
          <p>{self.fact}</p>]]></content:encoded></item></channel></rss>"""
        item, = cw.parse_rss(rss.encode(), self.source)
        self.assertEqual(item['summary'], self.fact)
        self.assertEqual(item['full_text'], self.fact)

    def test_atom_with_repeated_title(self):
        atom = f"""<feed xmlns="http://www.w3.org/2005/Atom"><entry>
          <title>MoonFall at JPL</title><link href="https://example.org/"/>
          <summary>5 Min Read MoonFall at JPL {self.fact}</summary></entry></feed>"""
        item, = cw.parse_atom(atom.encode(), self.source)
        self.assertEqual(item['summary'], self.fact)
        self.assertEqual(item['full_text'], self.fact)

    def test_page_header_after_sentence_and_legitimate_duration(self):
        first = 'The first flight lasted 5 min and covered 200 meters.'
        page = f'{first} 3 min read {self.header} {self.fact}'
        with patch.object(cw, 'extract_page_text', return_value=page):
            self.assertEqual(cw.gather_fact_sentences({'title': 'MoonFall'}), [first, self.fact])
        sentence = 'Após 5 minutos de leitura, os pesquisadores trocaram os textos.'
        self.assertEqual(cw.strip_formulaic_sentences_pt(f'<p>{sentence}</p>'), f'<p>{sentence}</p>')

    def test_svg_paths_related_cards_and_contacts_are_not_paragraphs(self):
        page = f"""<article><p>{self.fact}</p>
        <figure><p>Artist's concept of the planned mission to the south pole of the Moon.</p></figure>
        <svg><path d="M 10 12"/></svg><h2>Explore More</h2><span>3 min read</span>
        <p>Article</p><p>Media contacts: Jet Propulsion Laboratory, contact@example.org</p>
        </article>"""
        with patch.object(cw, 'fetch_page_html', return_value=page):
            self.assertEqual(cw.extract_page_text('https://example.org'), self.fact)

    def test_plain_header_after_unpunctuated_feed_preview(self):
        preview = 'Lunar exploration'
        self.assertEqual(cw.clean_article_text(f'{preview} 5 min read {self.header} {self.fact}'),
                         f'{preview} {self.fact}')

    def test_preserved_article_repaired_both_languages_without_losing_badge_or_source(self):
        source = cw._source_link_paragraph_html('https://example.org')
        dirty = f'5 min de leitura {self.header_pt} {self.fact_pt}'
        post = dict(body_pt=f'<p>{dirty}</p>{source}', sub_pt=dirty, excerpt_pt=dirty,
                    body_en=f'<p>5 min read {self.header} {self.fact}</p>',
                    highlights_en=[f'3 min read {self.fact}'], read_pt='4 min de leitura')
        self.assertTrue(cw.repair_formulaic_pt_post(post))
        self.assertEqual(post['body_pt'], f'<p>{self.fact_pt}</p>{source}')
        self.assertEqual(post['body'], post['body_pt'])
        self.assertEqual(post['sub_pt'], self.fact_pt)
        self.assertEqual(post['excerpt_pt'], self.fact_pt)
        self.assertEqual(post['highlights_en'], [self.fact])
        self.assertEqual(post['body_en'], f'<p>{self.fact}</p>')
        self.assertEqual(post['read_pt'], '4 min de leitura')

    def test_review_cannot_reintroduce_reading_badge(self):
        article = dict(title='MoonFall', summary=self.fact_pt, body=self.fact_pt, facts=[])
        self.assertTrue(cw._valid_review(article))
        self.assertFalse(cw._valid_review(dict(article, body=f'5 min de leitura {self.fact_pt}')))
        self.assertFalse(cw._valid_review(dict(article, facts=[f'3 min read {self.fact}'])))

    def test_three_sentences_in_opening_are_not_a_broken_summary(self):
        intro = 'Em Marte, as hélices geram sustentação. Na Lua, quase não há atmosfera. Por isso, a equipe usa propulsores.'
        body = f'<p>{intro}</p><p>{self.fact_pt}</p>'
        self.assertFalse(cw.summary_looks_broken(intro))
        self.assertEqual(cw.sanitize_body_html(body), body)

    def test_short_complete_sentence_beats_artificial_cut(self):
        full = self.fact_pt + ' ' + ('Para examinar a região em detalhes, os engenheiros planejam '
                                    'uma sequência de saltos entre as crateras mais próximas do polo sul.')
        self.assertEqual(cw.summary_excerpt(full, 180), self.fact_pt)
        self.assertEqual(cw.summary_excerpt(full, 260), full)
        self.assertEqual(cw.summary_excerpt('O salto foi de 2.5 km. Outra frase mais longa.', 16),
                         'O salto foi de 2.5 km.')

    def test_feed_credits_and_abstract_labels_do_not_become_facts(self):
        for label in ('Full disclaimer', 'Abstract:', 'MEDIA ADVISORY M26-097 NASA Headquarters'):
            self.assertEqual(cw.article_source_text(f'{label} {self.fact}'), self.fact)
        with patch.object(cw, 'extract_page_text', return_value='Full disclaimer ' + self.fact):
            self.assertEqual(cw.gather_fact_sentences({'summary': self.fact}), [self.fact])

    def test_shortened_copy_of_summary_is_not_a_highlight(self):
        fact = 'O primeiro teste levou dez minutos.'
        highlights = ['Em foco: ' + self.fact_pt.rsplit(' ', 2)[0], fact,
                      'Reportagem científica. Quando possível, confira a fonte primária citada.']
        self.assertEqual(cw.build_highlights('MoonFall', self.fact_pt, highlights, 'news', 'pt'), [fact])
