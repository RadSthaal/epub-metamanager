import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import batch
from epub_metadata import empty_fields


def book(**kw):
    f = empty_fields()
    f.update(title='the big book', language='en', **kw)
    return SimpleNamespace(fields=f, path=Path('x.epub'))


def run(bk, **rule):
    notes = []
    batch.apply_rule(bk.fields, rule, notes)
    return notes


def test_swap_sort():
    assert batch.swap_sort('Quinn, Meghan') == ('Meghan, Quinn', None)
    assert batch.swap_sort('Meghan, Quinn')[0] == 'Quinn, Meghan'
    assert batch.swap_sort('Quinn, Meghan & Doe, Jane')[0] == 'Meghan, Quinn & Jane, Doe'
    for bad in ('Smith, John, Jr.', 'Madonna', '', ', x'):
        assert batch.swap_sort(bad)[0] is None


def test_generate_sort_formats_and_ambiguity():
    a = ['Meghan Quinn', 'Jane Doe']
    assert batch.generate_sort(a, 'Lastname, Firstname')[0] == 'Quinn, Meghan & Doe, Jane'
    assert batch.generate_sort(a, 'Firstname, Lastname')[0] == 'Meghan, Quinn & Jane, Doe'
    assert batch.generate_sort(a, 'Firstname Lastname')[0] == 'Meghan Quinn & Jane Doe'
    assert batch.generate_sort(a, 'Lastname Firstname')[0] == 'Quinn Meghan & Doe Jane'
    assert batch.generate_sort(['Quinn, Meghan'], 'Lastname, Firstname')[0] == 'Quinn, Meghan'
    for odd in ('Ludwig van Beethoven', 'Martin Luther King Jr.', 'Acme Publishing Inc', 'A, B, C'):
        val, flagged = batch.generate_sort(['Meghan Quinn', odd], 'Lastname, Firstname')
        assert val is None and flagged == [odd]


def test_author_sort_never_touches_author():
    b = book(authors=['Meghan Quinn'], author_sort='x')
    run(b, field='author_sort', op='gen_sort', a='Lastname, Firstname')
    assert b.fields['author_sort'] == 'Quinn, Meghan' and b.fields['authors'] == ['Meghan Quinn']
    run(b, field='authors', op='swap_sort')   # forced onto author_sort
    assert b.fields['authors'] == ['Meghan Quinn'] and b.fields['author_sort'] == 'Meghan, Quinn'


def test_swap_ambiguous_reported():
    b = book(author_sort='Smith, John, Jr.')
    notes = run(b, field='author_sort', op='swap_sort')
    assert b.fields['author_sort'] == 'Smith, John, Jr.' and 'skipped' in notes[0]


@pytest.mark.parametrize('op,a,b2,expect', [
    ('set', 'X', '', 'X'), ('clear', '', '', ''), ('append', '!', '', 'the big book!'),
    ('prepend', '>', '', '>the big book'), ('replace', 'big', 'small', 'the small book'),
    ('regex', r'(\w+) (\w+)', r'\2 \1', 'big the book'), ('trim', '', '', 'the big book'),
    ('case', 'title', '', 'The Big Book'), ('case', 'upper', '', 'THE BIG BOOK')])
def test_text_ops(op, a, b2, expect):
    b = book()
    if op == 'clear':
        b.fields['publisher'] = 'P'
        run(b, field='publisher', op=op)
        assert b.fields['publisher'] == ''
        return
    run(b, field='title', op=op, a=a, b=b2)
    assert b.fields['title'] == ('the big book' if op == 'trim' else expect)
    if op == 'trim':
        b.fields['publisher'] = '  a \t b  '
        run(b, field='publisher', op='trim')
        assert b.fields['publisher'] == 'a b'


def test_bad_regex_and_required_field():
    b = book()
    assert 'Regex' in run(b, field='title', op='regex', a='(', b='')[0]
    assert b.fields['title'] == 'the big book'
    assert 'required' in run(b, field='title', op='clear')[0] and b.fields['title']


def test_tags_ops_no_duplicates_and_commas():
    b = book(tags=['A', 'b'])
    run(b, field='tags', op='add_tags', a='a, C; c\nD')
    assert b.fields['tags'] == ['A', 'b', 'C', 'D']
    run(b, field='tags', op='remove_tags', a='B')
    assert b.fields['tags'] == ['A', 'C', 'D']
    run(b, field='tags', op='set', a='x;y;x')
    assert b.fields['tags'] == ['x', 'y']


def test_authors_commas_not_split_and_copy():
    b = book(authors=['Smith, John'])
    run(b, field='authors', op='append', a=' Jr')
    assert b.fields['authors'] == ['Smith, John Jr']
    run(b, field='author_sort', op='copy', a='authors')
    assert b.fields['author_sort'] == 'Smith, John Jr'
    run(b, field='authors', op='set', a='A B & C D')
    assert b.fields['authors'] == ['A B', 'C D']


def test_preview_does_not_mutate_and_undo():
    bs = [book(publisher='a'), book(publisher='b')]
    rules = [{'field': 'publisher', 'op': 'append', 'a': '1'}, {'field': 'publisher', 'op': 'prepend', 'a': '>'}]
    res = batch.preview(bs, rules)
    assert bs[0].fields['publisher'] == 'a' and res[0][1]['publisher'] == ('a', '>a1')
    snap = batch.apply(bs, rules)
    assert [b.fields['publisher'] for b in bs] == ['>a1', '>b1']
    batch.undo(snap)
    assert [b.fields['publisher'] for b in bs] == ['a', 'b']


def test_presets_json(tmp_path):
    rules = [{'field': 'tags', 'op': 'add_tags', 'a': 'x', 'b': ''}]
    p = tmp_path / 'r.json'
    batch.save_rules(p, rules)
    assert batch.load_rules(p) == rules
    p.write_text('[{"field": "title", "op": "__import__"}]')
    with pytest.raises(ValueError):
        batch.load_rules(p)
