"""Cosmos Week editorial refinement pass.

This script runs *after* the main feed ingestion pipeline and applies a second,
portal-specific editorial curation layer. Its purpose is to keep the site from
feeling like a raw automated aggregator by enforcing source diversity, removing
administrative and off-mission items, standardising excerpts and rebuilding the
published set from the best available candidates in the current and archive
snapshots.

Design goals:
  - reduce bureaucratic / service / profile-like entries;
  - preserve scientific seriousness and avoid clickbait;
  - improve headline/deck consistency without rewriting facts;
  - strengthen source taxonomy and editorial notes;
  - keep the output compatible with the existing Phase 1 front end.
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

import fetch_news as cw

ROOT = Path(__file__).resolve().parents[1]
RULES_PATH = Path(__file__).with_name('editorial_rules.json')

CATEGORY_ORDER = [
    'Astronomia', 'Cosmologia', 'Astrofísica', 'Exoplanetas',
    'Física', 'Biologia', 'Química', 'Ciências da Terra'
]

COVERAGE_LABELS = {
    'agency': {'pt': 'Fonte institucional', 'en': 'Institutional source'},
    'journal': {'pt': 'Artigo científico', 'en': 'Research paper'},
    'preprint': {'pt': 'Preprint', 'en': 'Preprint'},
    'news': {'pt': 'Jornalismo científico', 'en': 'Science journalism'},
}

COVERAGE_NOTES = {
    'agency': {
        'pt': 'Fonte primária institucional. Boa para anúncio inicial e contexto operacional, mas não substitui validação independente.',
        'en': 'Primary institutional source. Useful for first disclosure and operational context, but not a substitute for independent validation.',
    },
    'journal': {
        'pt': 'Artigo científico publicado, com lastro editorial e revisão por pares.',
        'en': 'Published scientific paper with editorial screening and peer review.',
    },
    'preprint': {
        'pt': 'Preprint em circulação técnica. Resultado provisório, ainda sem revisão por pares formal.',
        'en': 'Preprint in technical circulation. Preliminary result, not yet peer reviewed.',
    },
    'news': {
        'pt': 'Cobertura jornalística de ciência. Sempre que possível, vale conferir o paper, o release técnico ou a fonte primária citada.',
        'en': 'Science journalism coverage. When possible, verify the cited paper, technical release or primary source.',
    },
}

EVIDENCE_LABELS = {
    'institutional_update': {'pt': 'Atualização institucional', 'en': 'Institutional update'},
    'peer_reviewed': {'pt': 'Evidência revisada', 'en': 'Peer-reviewed evidence'},
    'preprint': {'pt': 'Resultado provisório', 'en': 'Preliminary result'},
    'journalistic': {'pt': 'Cobertura jornalística', 'en': 'Journalistic coverage'},
}


def load_rules() -> dict:
    return json.loads(RULES_PATH.read_text(encoding='utf-8'))


RULES = load_rules()
EXCLUDE_TITLE_PATTERNS = [re.compile(p, re.I) for p in RULES['exclude_title_patterns']]
DOWNGRADE_TEXT_PATTERNS = [re.compile(p, re.I) for p in RULES['downgrade_text_patterns']]
OBS_GUIDE_PATTERNS = [re.compile(p, re.I) for p in RULES['observation_guide_patterns']]
SCIENCE_SIGNAL_TERMS = tuple(RULES['science_signal_terms'])
PUBLIC_INTEREST_TERMS = tuple(RULES['public_interest_terms'])
GENERIC_PERSON_TERMS = tuple(RULES['generic_person_title_terms'])
TARGET_POST_COUNT = int(RULES.get('target_post_count', 40))
CATEGORY_FLOOR = int(RULES.get('category_floor', 2))


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def normalize_source_name(name: str) -> str:
    clean = cw.collapse_ws(name or '')
    return RULES['source_aliases'].get(clean, clean)


def coverage_kind_for(post: dict) -> str:
    source = normalize_source_name(post.get('source') or '')
    if post.get('isPreprint') or post.get('sourceType') == 'preprint':
        return 'preprint'
    return RULES['source_coverage_kind'].get(source, 'agency')


def source_group_for(post: dict) -> str:
    source = normalize_source_name(post.get('source') or '')
    if source.startswith('Phys.org') or source.startswith('Phys. org'):
        return 'phys_org'
    kind = coverage_kind_for(post)
    if kind == 'agency':
        return 'primary_institutional'
    if kind == 'journal':
        return 'peer_reviewed_journals'
    if kind == 'preprint':
        return 'preprints'
    return 'science_journalism'


def evidence_key_for_kind(kind: str) -> str:
    if kind == 'preprint':
        return 'preprint'
    if kind == 'journal':
        return 'peer_reviewed'
    if kind == 'news':
        return 'journalistic'
    return 'institutional_update'


def normalized_haystack(post: dict) -> str:
    bits = [
        post.get('title_en') or post.get('title') or '',
        post.get('sub_en') or post.get('sub') or '',
        post.get('excerpt_en') or post.get('excerpt') or '',
        post.get('source') or '',
        post.get('srcUrl') or '',
    ]
    return cw.normalize_text(' '.join(bits))


def title_en(post: dict) -> str:
    return cw.collapse_ws(post.get('title_en') or post.get('title') or '')


def title_pt(post: dict) -> str:
    return cw.collapse_ws(post.get('title_pt') or post.get('title') or '')


def likely_person_only_title(title: str) -> bool:
    words = [w for w in re.split(r'\s+', title.strip()) if w]
    if not (1 < len(words) <= 5):
        return False
    if not all(w[:1].isupper() for w in words if w[:1].isalpha()):
        return False
    low = cw.normalize_text(title)
    return not any(term in low for term in GENERIC_PERSON_TERMS)


def story_kind(post: dict) -> str:
    title = title_en(post).strip(' .')
    low_title = cw.normalize_text(title)
    hay = normalized_haystack(post)

    if any(p.search(low_title) for p in EXCLUDE_TITLE_PATTERNS):
        return 'drop'
    if likely_person_only_title(title):
        return 'drop'
    if len(title.split()) <= 4 and not any(term in low_title for term in SCIENCE_SIGNAL_TERMS + PUBLIC_INTEREST_TERMS):
        return 'drop'
    if any(p.search(low_title) for p in OBS_GUIDE_PATTERNS):
        return 'guide'
    if any(p.search(hay) for p in DOWNGRADE_TEXT_PATTERNS):
        return 'ops'
    return 'science'


def published_utc(post: dict) -> datetime:
    try:
        published = datetime.fromisoformat(str(post.get('publishedIso') or ''))
        if published.tzinfo is None:
            published = published.replace(tzinfo=timezone.utc)
        return published.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return datetime.min.replace(tzinfo=timezone.utc)


def age_hours(post: dict) -> float:
    return max(0.0, (datetime.now(timezone.utc) - published_utc(post)).total_seconds() / 3600)


def refined_score(post: dict) -> int:
    score = int(post.get('score') or 0)
    hay = normalized_haystack(post)
    kind = coverage_kind_for(post)
    group = source_group_for(post)
    kind_story = story_kind(post)

    # Peso editorial: o portal deve favorecer fonte primária e periódico
    # revisado, usar jornalismo científico como ponte, e limitar agregadores.
    if group == 'primary_institutional':
        score += 5
    elif group == 'peer_reviewed_journals':
        score += 4
    elif group == 'phys_org':
        score -= 12
    elif kind == 'news':
        score -= 5
    elif kind == 'preprint':
        score -= 10

    if kind_story == 'guide':
        score -= 10
    elif kind_story == 'ops':
        score -= 24

    if any(term in hay for term in PUBLIC_INTEREST_TERMS):
        score += 6
    if any(term in hay for term in SCIENCE_SIGNAL_TERMS):
        score += 8

    hours = age_hours(post)
    if hours <= 48:
        score += 6
    elif hours <= 120:
        score += 3
    elif hours >= 240:
        score -= 4

    return max(0, min(100, score))


def smooth_title(text: str) -> str:
    text = cw.collapse_ws(text or '')
    text = re.sub(r'\s+([,.;:!?])', r'\1', text)
    text = text.replace(' .', '.').replace(' ,', ',')
    return text


def sentence_safe_excerpt(text: str, limit: int, fallback: str = '') -> str:
    # Os textos já passaram pela revisão. Manter intervalos, interrogações
    # e ressalvas intactos quando o trecho cabe no cartão.
    clean = cw.strip_html(text or '') or cw.strip_html(fallback or '')
    return cw.summary_excerpt(clean, limit)


def recalc_score_breakdown(post: dict, score: int, kind: str, kind_story: str) -> dict:
    base = dict(post.get('scoreBreakdown') or {})
    evidence = int(base.get('evidence', 0) or 0)
    relevance = int(base.get('relevance', 0) or 0)
    accessibility = int(base.get('accessibility', 0) or 0)
    novelty = int(base.get('novelty', 0) or 0)

    if kind == 'news':
        evidence = max(42, evidence - 18)
    elif kind == 'preprint':
        evidence = max(35, evidence - 25)
    elif kind == 'journal':
        evidence = max(evidence, 84)

    if kind_story == 'guide':
        relevance = max(30, relevance - 12)
    elif kind_story == 'ops':
        relevance = max(22, relevance - 24)

    if score >= 88:
        relevance = max(relevance, 84)
    elif score >= 78:
        relevance = max(relevance, 74)

    return {
        'source': max(0, min(100, int(base.get('source', 0) or 0))),
        'evidence': max(0, min(100, evidence)),
        'relevance': max(0, min(100, relevance)),
        'accessibility': max(0, min(100, accessibility)),
        'novelty': max(0, min(100, novelty)),
    }


def editorial_band(score: int) -> str:
    if score >= 92:
        return 'flagship'
    if score >= 80:
        return 'high'
    if score >= 68:
        return 'standard'
    return 'watch'


def refresh_post_fields(post: dict) -> dict:
    post = dict(post)
    post['source'] = normalize_source_name(post.get('source') or '')
    kind = coverage_kind_for(post)
    kind_story = story_kind(post)
    score = refined_score(post)
    band = editorial_band(score)
    evidence_key = evidence_key_for_kind(kind)

    title_pt_clean = smooth_title(post.get('title_pt') or post.get('title') or '')
    title_en_clean = smooth_title(post.get('title_en') or post.get('title') or '')
    post['title'] = title_pt_clean
    post['title_pt'] = title_pt_clean
    post['title_en'] = title_en_clean

    sub_pt = sentence_safe_excerpt(post.get('sub_pt') or post.get('excerpt_pt') or post.get('body_pt') or '', 180, fallback=title_pt_clean)
    sub_en = sentence_safe_excerpt(post.get('sub_en') or post.get('excerpt_en') or post.get('body_en') or '', 180, fallback=title_en_clean)
    excerpt_pt = sentence_safe_excerpt(post.get('excerpt_pt') or post.get('sub_pt') or post.get('body_pt') or '', 260, fallback=sub_pt or title_pt_clean)
    excerpt_en = sentence_safe_excerpt(post.get('excerpt_en') or post.get('sub_en') or post.get('body_en') or '', 260, fallback=sub_en or title_en_clean)

    post['sub'] = sub_pt
    post['sub_pt'] = sub_pt
    post['sub_en'] = sub_en
    post['excerpt'] = excerpt_pt
    post['excerpt_pt'] = excerpt_pt
    post['excerpt_en'] = excerpt_en

    facts_pt = post.get('highlights_pt') or post.get('highlights') or []
    # A natureza da fonte e o status de revisão por pares ficam na nota
    # de fonte. Os destaques são reservados aos fatos da própria matéria.
    post['highlights'] = cw.build_highlights(title_pt_clean, sub_pt or excerpt_pt, facts_pt, kind, 'pt')
    post['highlights_pt'] = post['highlights']

    post['coverageKind'] = kind
    post['coverageKindLabel'] = COVERAGE_LABELS[kind]['pt']
    post['coverageKindLabel_pt'] = COVERAGE_LABELS[kind]['pt']
    post['coverageKindLabel_en'] = COVERAGE_LABELS[kind]['en']
    post['sourceType'] = kind
    post['sourceTypeLabel'] = COVERAGE_LABELS[kind]['pt']
    post['sourceTypeLabel_pt'] = COVERAGE_LABELS[kind]['pt']
    post['sourceTypeLabel_en'] = COVERAGE_LABELS[kind]['en']
    post['sourceNote'] = COVERAGE_NOTES[kind]['pt']
    post['sourceNote_pt'] = COVERAGE_NOTES[kind]['pt']
    post['sourceNote_en'] = COVERAGE_NOTES[kind]['en']
    post['evidenceKey'] = evidence_key
    post['evidenceLabel'] = EVIDENCE_LABELS[evidence_key]['pt']
    post['evidenceLabel_pt'] = EVIDENCE_LABELS[evidence_key]['pt']
    post['evidenceLabel_en'] = EVIDENCE_LABELS[evidence_key]['en']
    post['editorialBand'] = band
    post['editorialBandLabel'] = cw.EDITORIAL_BANDS[band]['pt']
    post['editorialBandLabel_pt'] = cw.EDITORIAL_BANDS[band]['pt']
    post['editorialBandLabel_en'] = cw.EDITORIAL_BANDS[band]['en']
    post['score'] = score
    post['scoreBreakdown'] = recalc_score_breakdown(post, score, kind, kind_story)
    post['storyKind'] = kind_story
    post['lastModifiedIso'] = now_iso()
    return post


def load_run_new_slugs() -> set[str]:
    slugs = cw.load_run_new_slugs_marker()
    return set() if slugs is None else slugs


def load_candidate_pool() -> list[dict]:
    current = []
    archive = []
    new_slugs = load_run_new_slugs()
    if cw.POSTS_JSON.exists():
        current = json.loads(cw.POSTS_JSON.read_text(encoding='utf-8'))
    if cw.ARCHIVE_POSTS_JSON.exists():
        archive = json.loads(cw.ARCHIVE_POSTS_JSON.read_text(encoding='utf-8'))

    merged: dict[str, dict] = {}
    for item in archive + current:
        if not isinstance(item, dict):
            continue
        slug = cw.collapse_ws(str(item.get('slug') or ''))
        if not slug:
            continue
        merged[slug] = item

    pool: list[dict] = []
    for item in merged.values():
        slug = cw.collapse_ws(str(item.get('slug') or ''))
        if slug in new_slugs:
            pool.append(refresh_post_fields(item))
        else:
            # Existing articles are treated as immutable editorial artifacts.
            # They may be selected, sorted and republished in indexes, but their
            # text fields are not regenerated just because another workflow ran.
            pool.append(cw.mark_preserve_content(dict(item)))
    return pool


def choose_posts(pool: list[dict]) -> list[dict]:
    base_caps = defaultdict(lambda: 3, {k: int(v) for k, v in RULES['base_source_caps'].items()})
    max_caps = defaultdict(lambda: 5, {k: int(v) for k, v in RULES['max_source_caps'].items()})
    base_group_caps = defaultdict(lambda: TARGET_POST_COUNT, {k: int(v) for k, v in RULES.get('base_source_group_caps', {}).items()})
    max_group_caps = defaultdict(lambda: TARGET_POST_COUNT, {k: int(v) for k, v in RULES.get('max_source_group_caps', {}).items()})
    group_minimums = {k: int(v) for k, v in RULES.get('source_group_minimums', {}).items()}
    group_order = list(RULES.get('source_group_order') or [
        'primary_institutional',
        'peer_reviewed_journals',
        'science_journalism',
        'preprints',
    ])

    def post_story_kind(post: dict) -> str:
        return post.get('storyKind') or story_kind(post)

    science = [p for p in pool if post_story_kind(p) == 'science']
    guides = [p for p in pool if post_story_kind(p) == 'guide']
    ops = [p for p in pool if post_story_kind(p) == 'ops']

    def selection_priority(post: dict) -> tuple:
        # A nota de um artigo arquivado fica congelada. Priorizar o dia
        # de publicação evita que uma nota antiga bloqueie a renovação.
        published = published_utc(post)
        group = source_group_for(post)
        return (
            published.date(),
            int(post.get('score') or 0),
            group == 'primary_institutional',
            group == 'peer_reviewed_journals',
            published,
        )

    for collection in (science, guides, ops):
        collection.sort(key=selection_priority, reverse=True)

    selected: list[dict] = []
    seen: set[str] = set()
    per_source: Counter = Counter()
    per_group: Counter = Counter()
    per_category: Counter = Counter()

    def can_take(post: dict, caps: dict[str, int], group_caps: dict[str, int]) -> bool:
        slug = cw.collapse_ws(str(post.get('slug') or ''))
        source = normalize_source_name(post.get('source') or '')
        group = source_group_for(post)
        return (
            bool(slug)
            and slug not in seen
            and per_source[source] < caps[source]
            and per_group[group] < group_caps[group]
        )

    def take(post: dict) -> None:
        slug = cw.collapse_ws(str(post.get('slug') or ''))
        source = normalize_source_name(post.get('source') or '')
        group = source_group_for(post)
        seen.add(slug)
        per_source[source] += 1
        per_group[group] += 1
        per_category[post.get('cat') or 'Astronomia'] += 1
        selected.append(post)

    # 1) Piso por família editorial: garante presença real de fonte primária,
    # periódico e preprint relevante antes de completar por volume.
    for group in group_order:
        target = group_minimums.get(group, 0)
        while per_group[group] < target and len(selected) < TARGET_POST_COUNT:
            picked = False
            for post in science:
                if source_group_for(post) != group:
                    continue
                if can_take(post, base_caps, base_group_caps):
                    take(post)
                    picked = True
                    break
            if not picked:
                break

    # 2) Piso temático, ainda respeitando os limites-base.
    for category in CATEGORY_ORDER:
        while per_category[category] < CATEGORY_FLOOR and len(selected) < TARGET_POST_COUNT:
            picked = False
            for post in science:
                if post.get('cat') != category:
                    continue
                if can_take(post, base_caps, base_group_caps):
                    take(post)
                    picked = True
                    break
            if not picked:
                break

    # 3) Completa com ciência pura dentro dos limites-base.
    for post in science:
        if len(selected) >= TARGET_POST_COUNT:
            break
        if can_take(post, base_caps, base_group_caps):
            take(post)

    # 4) Relaxa até o teto máximo quando fontes melhores não tiverem volume.
    for post in science:
        if len(selected) >= TARGET_POST_COUNT:
            break
        if can_take(post, max_caps, max_group_caps):
            take(post)

    # 5) Guias e itens operacionais só entram no fim e ainda com teto máximo.
    for pool_name in (guides, ops):
        for post in pool_name:
            if len(selected) >= TARGET_POST_COUNT:
                break
            if can_take(post, max_caps, max_group_caps):
                take(post)

    # 6) Preenchimento de segurança: se o acervo atual não tiver periódicos ou
    # fontes suficientes dentro de algum teto por fonte, completa até 40 sem
    # liberar Phys.org acima do teto de grupo. Site vazio por excesso de pureza
    # também não é padrão internacional; é só uma vitrine com ansiedade.
    emergency_group_caps = defaultdict(lambda: TARGET_POST_COUNT)
    emergency_group_caps.update(max_group_caps)
    emergency_group_caps['phys_org'] = max_group_caps['phys_org']

    def can_take_emergency(post: dict) -> bool:
        slug = cw.collapse_ws(str(post.get('slug') or ''))
        group = source_group_for(post)
        return bool(slug) and slug not in seen and per_group[group] < emergency_group_caps[group]

    for post in science + guides + ops:
        if len(selected) >= TARGET_POST_COUNT:
            break
        if can_take_emergency(post):
            take(post)

    selected.sort(key=published_utc, reverse=True)
    for idx, post in enumerate(selected, start=1):
        post['id'] = idx
    return selected


def print_report(selected: list[dict], pool: list[dict]) -> None:
    counts_source = Counter(post.get('source') for post in selected)
    counts_cat = Counter(post.get('cat') for post in selected)
    counts_kind = Counter(post.get('coverageKind') for post in selected)
    dropped = Counter(post.get('storyKind') for post in pool)

    print(f'[editorial-refine] pool: {len(pool)} candidatos')
    print(f'[editorial-refine] saída: {len(selected)} posts')
    print(f'[editorial-refine] story kinds no pool: {dict(dropped)}')
    print(f'[editorial-refine] cobertura final: {dict(counts_kind)}')
    print('[editorial-refine] por categoria:')
    for category, count in sorted(counts_cat.items(), key=lambda item: (-item[1], item[0])):
        print(f'  - {category}: {count}')
    print('[editorial-refine] por fonte:')
    for source, count in sorted(counts_source.items(), key=lambda item: (-item[1], item[0])):
        print(f'  - {source}: {count}')


def main() -> None:
    if not cw.POSTS_JSON.exists():
        raise SystemExit('posts.json não encontrado. Execute primeiro scripts/fetch_news.py ou forneça o snapshot existente.')
    pool = load_candidate_pool()
    selected = choose_posts(pool)
    if not selected:
        raise SystemExit('Nenhum post elegível após a curadoria editorial.')
    print_report(selected, pool)
    cw.save_posts(selected)
    cw.remove_run_new_slugs_marker()
    print('[editorial-refine] artefatos reconstruídos com sucesso')


if __name__ == '__main__':
    main()
