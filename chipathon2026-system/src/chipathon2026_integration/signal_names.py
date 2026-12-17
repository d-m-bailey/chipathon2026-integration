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
