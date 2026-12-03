"""BibTeX export for the publication metadata available in the local library."""
import re


_ESCAPES = {'\\': r'\textbackslash{}', '~': r'\textasciitilde{}', '^': r'\textasciicircum{}'}


def bib_text(value):
    return re.sub(r'[\\{}&%$#_~^]', lambda m: _ESCAPES.get(m[0], '\\' + m[0]), ' '.join(str(value).split()))


def bibliography(sources):
    entries = []
    for source in sources:
        paper = source['paper']
        kind = {'journal': 'article', 'conference': 'inproceedings'}.get(paper.get('venue_kind'), 'misc')
        fields = {'title': '{' + bib_text(paper['title']) + '}',
                  'author': ' and '.join(bib_text(a) for a in paper.get('authors', []) if a),
                  'year': bib_text(paper.get('year') or ''), 'doi': bib_text(paper.get('doi') or '')}
        if paper.get('venue'):
            field = {'article': 'journal', 'inproceedings': 'booktitle'}.get(kind, 'howpublished')
            fields[field] = bib_text(paper['venue'])
        if paper.get('arxiv_id'):
            fields.update(eprint=bib_text(paper['arxiv_id']), archivePrefix='arXiv')
        lines = [f'  {name} = {{{value}}}' for name, value in fields.items() if value]
        entries.append(f"@{kind}{{pia{paper['id']},\n" + ',\n'.join(lines) + '\n}')
    return '\n\n'.join(entries) + '\n'
