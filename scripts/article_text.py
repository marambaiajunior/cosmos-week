"""Separação entre o texto das matérias e os elementos da página de origem."""
import re


# Um feed pode juntar o fim do resumo, o tempo de leitura e o começo do artigo.
# Não confundir o selo com uma duração no meio de uma frase científica.
_DURATION = r'\d{1,3}[\s-]*(?:min\.?|mins|minutes?|minutos?)\s+(?:de leitura|read)\b'
_READING_LABEL = re.compile(
    rf'(?:(?:^|(?<=[.!?;•])\s+)(?:tempo de leitura\s*:\s*|reading time\s*:\s*)?{_DURATION}'
    rf'|(?<!\S){_DURATION}(?=\s+(?-i:[A-ZÀ-ÖØ-Þ])))\s*(?:[|•·:–—-]\s*)?', re.I | re.M,
)
_NASA_PLACEHOLDER = re.compile(
    r'(?:Preparations for Next Moonwalk Simulations Underway \(and Underwater\)'
    r'|Preparativos para as próximas simulações de Moonwalk em andamento \(e subaquáticas\))'
    r'\s*', re.I,
)


def clean_article_text(text: str, title: str = '') -> str:
    """Remove o selo e o cabeçalho que o acompanha, preservando a frase seguinte."""
    if not _READING_LABEL.search(text):
        return text
    title = (title or '').strip()

    def remove_header(rest: str) -> str:
        placeholder = _NASA_PLACEHOLDER.match(rest)
        if placeholder:
            rest = rest[placeholder.end():]
        if title and rest[:len(title)].casefold() == title.casefold() and (
                len(rest) == len(title) or rest[len(title)].isspace()):
            rest = rest[len(title):].lstrip()
        return rest

    parts = _READING_LABEL.split(text)
    result = [parts[0], *(remove_header(part) for part in parts[1:])]
    return ' '.join(part.strip() for part in result if part.strip())
