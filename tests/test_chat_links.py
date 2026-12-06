import pytest

from src.chat.events import Focus
from src.chat.links import LinkGuard, clean_focus, clean_links
from tests.chat_helpers import sample_graph

GRAPH = sample_graph()


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("[Ben](node:Ben%20UFO)", "[Ben](node:Ben%20UFO)"),
        ("[Nobody](node:Nobody)", "Nobody"),
        ("[island](island:1)", "[island](island:1)"),
        ("[island](island:99)", "island"),
        ("[p](path:Ben%20UFO,Joy%20Orbison)", "[p](path:Ben%20UFO,Joy%20Orbison)"),
        ("[p](path:Ben%20UFO,Nobody)", "p"),
        ("[p](path:Ben%20UFO)", "p"),  # a path needs two ends
        ("[site](https://example.com/x)", "[site](https://example.com/x)"),
        ("[x](javascript:alert(1))", "[x](javascript:alert(1))"),  # not a link by the grammar
        ("[x](javascript:alert)", "x"),
        ("[Björk](node:Bj%C3%B6rk)", "[Björk](node:Bj%C3%B6rk)"),
    ],
)
def test_clean_links(text, expected):
    assert clean_links(text, GRAPH) == expected


def stream(pieces: list[str]) -> list[str]:
    guard = LinkGuard(GRAPH)
    return [guard.feed(p) for p in pieces] + [guard.flush()]


def test_a_link_split_across_deltas_is_held_until_complete():
    out = stream(["See [Ben UFO](node:Ben%20", "UFO) now."])
    assert out == ["See ", "[Ben UFO](node:Ben%20UFO) now.", ""]


def test_an_unknown_link_split_across_deltas_becomes_plain_text():
    assert "".join(stream(["Ask [Some", "one](node:Some", "one)!"])) == "Ask Someone!"


def test_plain_brackets_are_not_held_forever():
    out = stream(["a [note] here", " and more"])
    assert out[0] == "a [note] here"  # "[note]" followed by text isn't a link


def test_held_text_is_released_at_the_end():
    assert stream(["trailing [unfinished"]) == ["trailing ", "[unfinished"]


def test_very_long_held_text_is_released():
    long = "[" + "x" * 400
    assert stream([long])[0] == long


@pytest.mark.parametrize(
    ("focus", "kept_ids"),
    [
        (Focus("f", "nodes", ("Ben UFO", "Nobody"), "two"), ("Ben UFO",)),
        (Focus("f", "nodes", ("Nobody",), "none"), None),
        (Focus("f", "path", ("Ben UFO", "Joy Orbison"), "p"), ("Ben UFO", "Joy Orbison")),
        (Focus("f", "path", ("Ben UFO", "Nobody", "Joy Orbison"), "p"), None),
        (Focus("f", "island", (), "i", community_key=1), ()),
        (Focus("f", "island", (), "i", community_key=42), None),
    ],
)
def test_clean_focus(focus, kept_ids):
    result = clean_focus(focus, GRAPH)
    assert (None if result is None else result.node_ids) == kept_ids
