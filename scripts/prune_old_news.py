#!/usr/bin/env python3
"""Poda do acervo Cosmos Week: mantém só as notícias mais recentes.

Decisão de 12/12/2026: o site guarda apenas as 100 notícias mais recentes.
Este script aplica o teto uma vez sobre os arquivos atuais e pode ser
rodado de novo a qualquer momento (idempotente). O gerador diário
(fetch_news.py) já mantém o mesmo teto a cada atualização.

O que faz:
  1. Lê all_posts.json, ordena por publishedIso (mais recente primeiro)
     e mantém os 100 primeiros, renumerando os ids.
  2. Filtra posts.json e posts.js para os slugs mantidos.
  3. Apaga as pastas noticia/<slug> e en/news/<slug> fora do acervo.
     Links antigos caem na página 404, que redireciona para a home.
  4. Injeta a camada de navegação moderna nas páginas mantidas.

Depois de rodar, regenere os índices derivados:
  node scripts/build_archive_index.mjs
  node scripts/build_sitemap.mjs
"""

import html as html_lib
import json
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAX_ARCHIVE_POSTS = 100
NAV_CSS = '<link rel="stylesheet" href="/assets/css/nav-modern.css">'
NAV_JS = '<script defer src="/assets/js/nav-modern.js"></script>'


def sort_key(post: dict) -> str:
    return str(post.get('publishedIso') or post.get('lastModifiedIso') or '')


SHELL_PAGES = [
    'index.html', 'arquivo/index.html', 'sobre/index.html', 'padroes/index.html',
    'guias/index.html', 'livro/vortice-maligno/index.html',
    'en/index.html', 'en/archive/index.html', 'en/about/index.html',
    'en/standards/index.html',
]


def refresh_shell_static(kept: list[dict], root: Path | None = None) -> int:
    """Troca links estáticos de notícias podadas nas páginas principais.

    As listas da barra lateral e o JSON-LD são conteúdo de reserva (o
    app.js renderiza por cima), mas não podem apontar para páginas
    removidas, senão a validação do site reprova.

    Rodadas #441 e #443 (21 e 22/12/2026): este passo existia só como
    modo manual (--refresh-shell) e o workflow diário não o executava,
    então arquivo, sobre, padrões e equivalentes EN seguiram linkando
    para 17 matérias podadas e a validação derrubou a coleta. Quem
    chama agora é o próprio gerador (fetch_news.save_posts), a cada
    rodada, com a raiz do site que ele está gerando.
    """
    base = root if root is not None else ROOT
    changed = 0
    for relative in SHELL_PAGES:
        path = base / relative
        if not path.is_file():
            continue
        is_en = relative.startswith('en/')
        route = 'en/news' if is_en else 'noticia'
        lang = 'en' if is_en else 'pt'
        text = path.read_text(encoding='utf-8')
        original = text

        def url(post):
            return f"https://www.cosmosweek.com/{route}/{post['slug']}/"

        def title(post):
            return html_lib.escape(str(post.get(f'title_{lang}') or post.get('title') or ''))

        counter = {'trend': 0, 'side': 0, 'ld': 0}

        def trend_repl(_match):
            idx = counter['trend']
            counter['trend'] += 1
            post = kept[idx % len(kept)]
            meta = html_lib.escape(f"{post.get('cat') or ''} · {post.get(f'read_{lang}') or ''}")
            return (
                f'<a class="trend-item" href="{url(post)}">'
                f'<div class="trend-num">{idx + 1}</div><div>'
                f'<div class="trend-title">{title(post)}</div>'
                f'<div class="trend-meta">{meta}</div></div></a>'
            )

        def side_repl(_match):
            idx = counter['side']
            counter['side'] += 1
            post = kept[idx % len(kept)]
            kicker = html_lib.escape(str(post.get(f'time_{lang}') or post.get('cat') or ''))
            meta = html_lib.escape(f"{post.get(f'date_{lang}') or ''} · {post.get(f'read_{lang}') or ''}")
            return (
                f'<a class="sidebar-story-item" href="{url(post)}">'
                f'<div class="sidebar-story-kicker">{kicker}</div>'
                f'<div class="sidebar-story-title">{title(post)}</div>'
                f'<div class="sidebar-story-meta">{meta}</div></a>'
            )

        def ld_repl(match):
            idx = counter['ld']
            counter['ld'] += 1
            post = kept[idx % len(kept)]
            name = json.dumps(str(post.get(f'title_{lang}') or post.get('title') or ''), ensure_ascii=False)
            return f'"url": "{url(post)}", "name": {name}'

        def hero_repl(match):
            idx = counter['hero']
            counter['hero'] += 1
            post = kept[idx % len(kept)]
            cls = match.group(1)
            headline_cls = 'headline-xl' if cls == 'hero-primary' else 'headline-lg'
            img = html_lib.escape(str(post.get('img') or ''), quote=True)
            deck = html_lib.escape(str(post.get(f'sub_{lang}') or post.get(f'excerpt_{lang}') or ''))
            meta = html_lib.escape(f"{post.get(f'date_{lang}') or ''}")
            read = html_lib.escape(str(post.get(f'read_{lang}') or ''))
            cat = html_lib.escape(str(post.get('cat') or ''))
            cat_cls = html_lib.escape(str(post.get('catCls') or ''), quote=True)
            open_label = 'Open story' if is_en else 'Abrir matéria'
            return (
                f'<a class="{cls}" href="{url(post)}">'
                f'<img alt="{title(post)}" decoding="async" loading="lazy" src="{img}"/>'
                f'<div class="hero-overlay"></div><div class="hero-content">'
                f'<div class="label-row"><span class="label {cat_cls}">{cat}</span></div>'
                f'<h2 class="{headline_cls}">{title(post)}</h2>'
                f'<p class="deck">{deck}</p>'
                f'<div class="meta-row"><span>{meta}</span><span>{read}</span>'
                f'<span>{open_label}</span></div></div></a>'
            )

        def card_repl(match):
            idx = counter['card']
            counter['card'] += 1
            post = kept[idx % len(kept)]
            cls = match.group(1)
            img = html_lib.escape(str(post.get('img') or ''), quote=True)
            deck = html_lib.escape(str(post.get(f'sub_{lang}') or post.get(f'excerpt_{lang}') or ''))
            date = html_lib.escape(str(post.get(f'date_{lang}') or ''))
            read = html_lib.escape(str(post.get(f'read_{lang}') or ''))
            cat = html_lib.escape(str(post.get('cat') or ''))
            cat_cls = html_lib.escape(str(post.get('catCls') or ''), quote=True)
            source = html_lib.escape(str(post.get('source') or ''))
            if cls.startswith('visual-card'):
                return (
                    f'<a class="{cls}" href="{url(post)}">'
                    f'<img alt="{title(post)}" decoding="async" loading="lazy" src="{img}"/>'
                    f'<div class="visual-card-overlay"></div><div class="visual-card-body">'
                    f'<div class="visual-card-top"><div class="label-row">'
                    f'<span class="label {cat_cls}">{cat}</span></div></div>'
                    f'<div class="visual-card-bottom"><h3 class="headline-lg">{title(post)}</h3>'
                    f'<div class="meta-row"><span>{cat}</span><span>{date}</span>'
                    f'<span>{source}</span></div></div></div></a>'
                )
            return (
                f'<a class="{cls}" href="{url(post)}">'
                f'<div class="card-cover"><img alt="{title(post)}" decoding="async" '
                f'loading="lazy" src="{img}"/></div>'
                f'<div class="card-body"><div class="label-row">'
                f'<span class="label {cat_cls}">{cat}</span></div>'
                f'<h3 class="headline-md">{title(post)}</h3>'
                f'<p class="deck small">{deck}</p>'
                f'<div class="meta-row"><span>{date}</span><span>{read}</span>'
                f'<span>{source}</span></div></div></a>'
            )

        counter['hero'] = 0
        counter['card'] = 0
        text = re.sub(
            r'<a class="(story-card|visual-card(?: compact)?|compact-item)" href="https://www\.cosmosweek\.com/(?:noticia|en/news)/[^"]*">.*?</a>',
            card_repl,
            text,
        )
        text = re.sub(
            r'<a class="(hero-primary|hero-side-card)" href="https://www\.cosmosweek\.com/(?:noticia|en/news)/[^"]*">.*?</a>',
            hero_repl,
            text,
        )
        text = re.sub(r'<a class="trend-item" href="[^"]*">.*?</a>', trend_repl, text)
        text = re.sub(r'<a class="sidebar-story-item" href="[^"]*">.*?</a>', side_repl, text)
        text = re.sub(
            r'"url": "https://www\.cosmosweek\.com/(?:noticia|en/news)/[^"]+/", "name": "(?:[^"\\]|\\.)*"',
            ld_repl,
            text,
        )
        if text != original:
            path.write_text(text, encoding='utf-8')
            changed += 1
    return changed


def main() -> int:
    archive_path = ROOT / 'all_posts.json'
    posts = json.loads(archive_path.read_text(encoding='utf-8'))
    if '--refresh-shell' in sys.argv:
        # Modo do workflow diário: só atualiza as listas estáticas das
        # páginas principais a partir do acervo já podado pelo gerador.
        kept = sorted(
            (p for p in posts if isinstance(p, dict) and p.get('slug')),
            key=sort_key,
            reverse=True,
        )[:MAX_ARCHIVE_POSTS]
        print(f'Páginas principais atualizadas: {refresh_shell_static(kept)}.')
        return 0
    if not isinstance(posts, list) or not posts:
        print('all_posts.json vazio ou inválido, nada a podar.')
        return 1

    posts = sorted(
        (p for p in posts if isinstance(p, dict) and p.get('slug')),
        key=sort_key,
        reverse=True,
    )
    kept = posts[:MAX_ARCHIVE_POSTS]
    removed_posts = len(posts) - len(kept)
    for idx, post in enumerate(kept, start=1):
        post['id'] = idx
    archive_path.write_text(
        json.dumps(kept, ensure_ascii=False, indent=2), encoding='utf-8'
    )
    keep_slugs = {post['slug'] for post in kept}
    print(f'all_posts.json: {len(posts)} -> {len(kept)} notícias ({removed_posts} removidas).')

    # Capa (posts.json/posts.js): as 40 mais recentes do acervo mantido,
    # mesmo tamanho que o gerador diário produz.
    for name in ('posts.json',):
        path = ROOT / name
        if not path.exists():
            continue
        current = json.loads(path.read_text(encoding='utf-8'))
        filtered = kept[:40]
        path.write_text(json.dumps(filtered, ensure_ascii=False, indent=2), encoding='utf-8')
        print(f'{name}: {len(current)} -> {len(filtered)} notícias (40 mais recentes do acervo).')
        js_path = ROOT / 'posts.js'
        js_path.write_text(
            '// Dados atualizados automaticamente para o Cosmos Week\n\nwindow.postsData = '
            + json.dumps(filtered, ensure_ascii=False, indent=2) + ';\n',
            encoding='utf-8',
        )
        print('posts.js regenerado a partir de posts.json.')

    removed_dirs = 0
    injected = 0
    for base in (ROOT / 'noticia', ROOT / 'en' / 'news'):
        if not base.is_dir():
            continue
        for child in sorted(base.iterdir()):
            if child.is_symlink() or not child.is_dir():
                continue
            page = child / 'index.html'
            if child.name not in keep_slugs:
                if page.is_file():
                    shutil.rmtree(child)
                    removed_dirs += 1
                continue
            if page.is_file():
                html = page.read_text(encoding='utf-8')
                if 'nav-modern.css' not in html:
                    html = html.replace(
                        '<link rel="stylesheet" href="/assets/css/article-base-9074bbeafde7.css">',
                        '<link rel="stylesheet" href="/assets/css/article-base-9074bbeafde7.css">\n  '
                        + NAV_CSS + '\n  ' + NAV_JS,
                    )
                    if 'nav-modern.css' not in html:
                        html = html.replace('</head>', '  ' + NAV_CSS + '\n  ' + NAV_JS + '\n</head>')
                    page.write_text(html, encoding='utf-8')
                    injected += 1
    print(f'Pastas de notícias removidas: {removed_dirs}. Páginas mantidas com navegação nova: {injected}.')
    refreshed = refresh_shell_static(kept)
    print(f'Páginas principais com listas estáticas atualizadas: {refreshed}.')
    print('Rode agora: node scripts/build_archive_index.mjs && node scripts/build_sitemap.mjs')
    return 0


if __name__ == '__main__':
    sys.exit(main())
