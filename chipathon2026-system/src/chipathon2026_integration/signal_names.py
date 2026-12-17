"""Shared layout-to-interface matching: exact bases, case-insensitive qualifiers."""
import re


def split_bus(name):
    match = re.search(r'\[\d+\]$', name)
    return (name[:match.start()], match.group()) if match else (name, '')


def layout_matches(base, qualifier, texts, bare_alias=False):
    stem, index = split_bus(base)
    if qualifier is None:
        return {text for text in texts if text == base}
    prefix = stem + '_'
    expected = qualifier + index
    return {text for text in texts if
            (bare_alias and text == base) or
            (text.startswith(prefix) and text[len(prefix):].casefold() == expected.casefold())}


def bare_output_bases(bases):
    """Require bare outputs for both ends of an OUT-related base-name pair."""
    bases = set(bases)
    affected = set()
    for base in bases:
        for other in bases - {base}:
            if layout_matches(base, 'OUT', [other]):
                affected.update((base, other))
    return affected


def prohibited_output_texts(bases, texts, output_bases=None):
    bases = set(bases)
    affected = bare_output_bases(bases)
    if output_bases is not None:
        affected &= set(output_bases)
    return {text for base in affected
            for text in layout_matches(base, 'OUT', texts) if text not in bases}
