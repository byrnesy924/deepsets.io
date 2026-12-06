"""Grounded links and focus (contract 6.3, 6.6 #3), applied while the answer streams.
The front end provides the links to nodes/edges for the user to investigate

The model's text arrives in arbitrary pieces, so a link can be split across deltas:
"... see [Ben UFO](node:Ben%20" + "UFO) ...". `LinkGuard` holds back text from a `[` that could
still become a link, releases it once the link is complete (or clearly isn't one), and turns
links whose ids aren't in this graph version into plain text. So the browser never receives a
half-written link or a link to an artist it can't show.
"""

import re
from urllib.parse import unquote

from src.chat.events import Focus
from src.chat.graph import ChatGraph

# A complete Markdown link: [label](target). Labels have no brackets or newlines; targets have
# no spaces or parentheses (ids are percent-encoded, contract 6.3).
LINK = re.compile(r"\[([^\[\]\n]*)\]\(([^()\s]*)\)")
# Text that could still grow into a link: "[", "[label", "[label]", "[label](", "[label](node:Be".
LINK_PREFIX = re.compile(r"\[[^\[\]\n]*(\](\([^()\s]*)?)?")
MAX_HOLD = 300  # held text longer than this isn't a link: release it as it is


def _link_ok(target: str, graph: ChatGraph) -> bool:
    scheme, _, rest = target.partition(":")
    match scheme.lower():
        case "node":
            return graph.has_node(unquote(rest))
        case "island":
            return rest.isdigit() and graph.has_island(int(rest))
        case "path":
            ids = [unquote(part) for part in rest.split(",")]
            return len(ids) >= 2 and all(graph.has_node(i) for i in ids)
        case "https":
            return True
        case _:
            return False  # javascript:, data:, relative URLs...: the browser drops them anyway


def clean_links(text: str, graph: ChatGraph) -> str:
    """Every complete link either kept or replaced by its label."""
    return LINK.sub(lambda m: m.group(0) if _link_ok(m.group(2), graph) else m.group(1), text)


class LinkGuard:
    def __init__(self, graph: ChatGraph):
        self._graph = graph
        self._held = ""

    def feed(self, text: str) -> str:
        """Add model text; returns the part that is safe to send now (may be empty)."""
        buffer = self._held + text
        cut = self._hold_from(buffer)
        self._held = buffer[cut:]
        return clean_links(buffer[:cut], self._graph)

    def flush(self) -> str:
        """End of the answer: release everything still held (cleaned)."""
        rest, self._held = self._held, ""
        return clean_links(rest, self._graph)

    @staticmethod
    def _hold_from(text: str) -> int:
        """Where the unfinished link starts, or len(text) if nothing needs holding."""
        start = text.find("[")
        while start != -1:
            if complete := LINK.match(text, start):
                start = text.find("[", complete.end())
                continue
            prefix = LINK_PREFIX.match(text, start)
            if prefix and prefix.end() == len(text) and len(text) - start <= MAX_HOLD:
                return start
            start = text.find("[", start + 1)
        return len(text)


def clean_focus(focus: Focus, graph: ChatGraph) -> Focus | None:
    """The focus with unknown ids removed, or None if nothing meaningful is left."""
    known = tuple(i for i in focus.node_ids if graph.has_node(i))
    match focus.kind:
        case "path":  # a path with a gap is not a path
            ok = len(known) == len(focus.node_ids) >= 2
        case "island":
            key = focus.community_key
            ok = isinstance(key, int) and graph.has_island(key)
        case _:
            ok = bool(known)
    if not ok:
        return None
    return Focus(focus.focus_id, focus.kind, known, focus.label, focus.community_key)
