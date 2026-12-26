"""Export the graph as the versioned JSON contract read by the web front end (``web/``).

Contract: docs/front_end_design.md, section "1.1 Graph contract v1". Any change to the shape of
the output is a contract change: bump ``SCHEMA_VERSION`` (in ``src/graph_contract.py``) and
update the doc and ``web/src/datasource/contract.ts`` together.

Edges come from ``src/network_analytics.py`` (no edge logic lives here). Communities
(``src/web_communities.py``, warm-started Leiden) and layout are computed offline so the browser
does no heavy work and renders identically every time.

Both warm-start from the previous run (``PATHS.processed.web_layout_state``) so the map stays
stable when the data is refreshed; see ``src/web_layout.py``.

Input: the latest silver run (``src/silver.py``), or ``--silver-run <runId>``; the legacy
cleaned parquet only if no silver run exists yet. The run id is deliberately not written into
the payload (it would change ``graphVersion`` for identical data); it goes in the graph manifest.
Set details (title, event, YouTube link) come from the latest ``sets_table`` silver run,
if any (``src/web_sets.py``).

Run: ``uv run python -m src.export_web_graph``
  ``--fresh-communities``: recompute communities from scratch (do this every few months, as
  warm-started communities drift); the layout still warm-starts, so the map moves little.
  ``--relayout``: fresh communities and a fresh layout (a new map).
"""

import json
import random
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pandas as pd

from src.config import SEED
from src.graph_contract import (  # noqa: F401 (re-exported: callers use ewg.SCHEMA_VERSION etc.)
    EDGE_TYPES,
    SCHEMA_VERSION,
    UNHASHED_FIELDS,
    content_hash,
    graph_version,
)
from src.network_analytics import create_edglist
from src.silver import describe_input, get_silver_run, git_revision, latest_silver_run
from src.silver_sets import TABLE as SETS_TABLE
from src.utils.data_loading import PATHS
from src.web_communities import initial_membership, leiden_communities
from src.web_layout import (
    LayoutState,
    StableCommunityLayout,
    community_layout,
    undirected_weights,
)
from src.web_plays import build_plays, plays_hash
from src.web_sets import build_sets, sets_hash

COORD_BOUND = 1000.0  # positions are scaled into [-COORD_BOUND, COORD_BOUND]

Positions = Mapping[str, tuple[float, float]]
# (edges, nodes) -> positions; nodes has columns Node and Community. Layouts should use
# one unit = typical spacing between neighbouring nodes (community_layout does), because node
# sizes are expressed relative to it.
Layout = Callable[[pd.DataFrame, pd.DataFrame], Positions]
# (edges, nodes) -> community of every node, numbered by size (0 = largest).
Communities = Callable[[pd.DataFrame, pd.DataFrame], Mapping[str, int]]

# Node radius in layout units (= typical node spacing): leaves ~0.35, a 300-play hub ~1.1.
NODE_BASE = 0.25
NODE_GROWTH = 0.15


def igraph_layout(edges: pd.DataFrame, nodes: pd.DataFrame, seed: int = SEED) -> Positions:
    """Seeded DrL layout of the whole graph at once (igraph, C implementation). Superseded by
    ``src.web_layout.community_layout``; kept for comparison.

    Direction is ignored for layout: two artists are pulled together however they are linked.
    """
    import igraph as ig  # imported here: only the exporter needs it, not the rest of src/

    node_ids: Sequence[str] = nodes["Node"].tolist()
    index = {node: i for i, node in enumerate(node_ids)}
    pairs = undirected_weights(edges)
    graph = ig.Graph(
        n=len(node_ids), edges=list(zip(pairs["A"].map(index), pairs["B"].map(index), strict=True))
    )
    ig.set_random_number_generator(random.Random(seed))
    coords = graph.layout_drl(weights=pairs["Weight"].astype(float).tolist())
    return {
        node: (float(x), float(y)) for node, (x, y) in zip(node_ids, coords.coords, strict=True)
    }


def scale_positions(
    positions: Positions, bound: float = COORD_BOUND
) -> tuple[dict[str, tuple[float, float]], float]:
    """Centre the bounding box on the origin, scale (keeping aspect ratio) so the farthest
    coordinate is ``bound``, and round to 2 dp to keep the file small.

    Returns the positions and the scale factor (output units per layout unit)."""
    if not positions:
        return {}, 1.0
    xy = np.array(list(positions.values()), dtype=float)
    xy -= (xy.min(axis=0) + xy.max(axis=0)) / 2
    extent = np.abs(xy).max()
    factor = bound / extent if extent > 0 else 1.0
    xy *= factor
    scaled = {
        node: (round(x, 2), round(y, 2))
        for node, (x, y) in zip(positions, xy.tolist(), strict=True)
    }
    return scaled, factor


def weighted_degree(edges: pd.DataFrame) -> pd.Series:
    """Sum of Weight over every edge touching the node (in + out, all types)."""
    ends = pd.concat(
        [
            edges[["Source", "Weight"]].rename(columns={"Source": "Node"}),
            edges[["Target", "Weight"]].rename(columns={"Target": "Node"}),
        ]
    )
    return ends.groupby("Node")["Weight"].sum()


def node_size(degree: int, unit: float = 1.0) -> float:
    """Node radius in coordinate units (the front end draws sizes in graph space, so nodes
    scale with zoom like map features). Log of weighted degree so hubs don't swamp islands;
    ``unit`` converts layout units to output coordinates."""
    return round(unit * (NODE_BASE + NODE_GROWTH * float(np.log1p(degree))), 3)


def build_web_graph(
    df: pd.DataFrame,
    layout: Layout = community_layout,
    communities: Communities = leiden_communities,
    source: str = "cleaned_boiler_room_data.parquet",
    generated_at: datetime | None = None,
    set_details: pd.DataFrame | None = None,
) -> dict:
    """Build the contract-v1 payload from the cleaned track table. Pure apart from ``layout``
    and ``communities``.

    Nodes are ordered by weighted degree (descending, then name), so the most connected
    artists come first; later tiered loading can take a prefix as the overview.
    """
    edges, nodes = create_edglist(df)
    community = nodes["Node"].map(communities(edges, nodes[["Node"]]))
    nodes = nodes.assign(Community=community, CommunitySize=community.map(community.value_counts()))
    degree = weighted_degree(edges)
    nodes = nodes.assign(Degree=nodes["Node"].map(degree).astype(int))
    nodes = nodes.sort_values(["Degree", "Node"], ascending=[False, True], ignore_index=True)

    positions, unit = scale_positions(layout(edges, nodes[["Node", "Community"]]))
    node_records = [
        {
            "id": row.Node,
            "label": row.Node,
            "x": positions[row.Node][0],
            "y": positions[row.Node][1],
            "size": node_size(row.Degree, unit),
            "community": int(row.Community),
            "communitySize": int(row.CommunitySize),
            "degree": int(row.Degree),
        }
        for row in nodes.itertuples(index=False)
    ]
    edge_records = [
        {"source": s, "target": t, "type": et, "weight": int(w)}
        for s, t, et, w in edges[["Source", "Target", "EdgeType", "Weight"]].itertuples(
            index=False, name=None
        )
    ]
    sets_file = build_sets(df, set_details, nodes["Node"])
    generated_at = (generated_at or datetime.now(UTC)).astimezone(UTC)
    payload = {
        "schemaVersion": SCHEMA_VERSION,
        "generatedAt": generated_at.isoformat(timespec="seconds").replace("+00:00", "Z"),
        "source": source,
        "stats": {
            "nodes": len(node_records),
            "edges": len(edge_records),
            "communities": int(nodes["Community"].nunique()),
        },
        "playsHash": plays_hash(build_plays(df)),
        "nodes": node_records,
        "edges": edge_records,
    }
    if sets_file is not None:  # no set_id in the legacy input: no sets section on the map
        payload["setsHash"] = sets_hash(sets_file)
    return {"graphVersion": graph_version(generated_at, payload), **payload}


def build_graph_manifest(
    payload: Mapping,
    *,
    silver_run_id: str | None,
    input_record: Mapping,
    sets_run_id: str | None = None,
    fresh_communities: bool,
    relayout: bool,
    stability: str,
    revision: Mapping,
) -> dict:
    """Lineage of one export, written next to the graph and uploaded with it on publish
    (``web-state/<graphVersion>/manifest.json``). Kept out of the payload so that identical
    data keeps an identical ``graphVersion`` whichever silver run or machine produced it."""
    return {
        "graphVersion": payload["graphVersion"],
        "schemaVersion": payload["schemaVersion"],
        "generatedAt": payload["generatedAt"],
        "silverRunId": silver_run_id,  # None: read the legacy parquet (no silver run yet)
        "setsRunId": sets_run_id,  # sets_table run; None: details from tracks only
        "input": dict(input_record),  # uri (relative to the repo), bytes, sha256
        "flags": {"freshCommunities": fresh_communities, "relayout": relayout},
        "stats": dict(payload["stats"]),
        "stability": stability,
        **revision,  # gitCommit, gitDirty
    }


def write_web_graph(payload: dict, path: Path) -> None:
    """Compact UTF-8 JSON (names keep their accents; no whitespace)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))


def write_plays(shards: Mapping[str, bytes], folder: Path) -> None:
    """The plays shards (``src/web_plays.py``), replacing any from an earlier export."""
    folder.mkdir(parents=True, exist_ok=True)
    for stale in folder.glob("*.json"):
        stale.unlink()
    for name, data in shards.items():
        (folder / f"{name}.json").write_bytes(data)


def write_sets(data: bytes | None, path: Path) -> None:
    """The sets file (``src/web_sets.py``); removed when this build has none, so a stale file
    can't be published with a graph it doesn't belong to."""
    if data is None:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def read_layout_state(path: Path) -> LayoutState | None:
    """The previous run's layout state, or None if there is none yet."""
    if not path.is_file():
        return None
    return LayoutState.from_json(json.loads(path.read_text(encoding="utf-8")))


def write_layout_state(state: LayoutState, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state.to_json(), separators=(",", ":")), encoding="utf-8")


def stability_report(previous: LayoutState | None, current: LayoutState) -> str:
    """One line on how much of the previous map was kept."""
    if previous is None:
        return f"fresh layout: {len(current.islands)} islands"
    kept_islands = len(current.islands.keys() & previous.islands.keys())
    kept_nodes = sum(
        1
        for n, (u, v, k) in current.nodes.items()
        if n in previous.nodes
        and previous.nodes[n][2] == k
        and abs(previous.nodes[n][0] - u) < 1e-4
        and abs(previous.nodes[n][1] - v) < 1e-4
    )
    return (
        f"warm start: {kept_islands}/{len(current.islands)} islands kept, "
        f"{len(current.islands) - kept_islands} new; "
        f"{kept_nodes}/{len(current.nodes)} core nodes unmoved within their island"
    )


def main(argv: list[str] | None = None) -> int:
    """Command-line entry point; also called by ``src.refresh_web_graph``."""
    import argparse
    import gzip

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--fresh-communities",
        action="store_true",
        help="recompute communities from scratch (layout still warm-starts); every few months",
    )
    parser.add_argument(
        "--relayout",
        action="store_true",
        help="ignore the previous state: fresh communities and a fresh layout",
    )
    parser.add_argument(
        "--silver-run",
        metavar="RUN_ID",
        help="silver run to read (default: the latest committed run)",
    )
    args = parser.parse_args(argv)

    run = get_silver_run(args.silver_run) if args.silver_run else latest_silver_run()
    if run is None:  # before the first `src.main` run with silver: legacy file
        input_path = PATHS.processed.cleaned_boiler_room_data_parquet
        print(f"WARNING: no silver runs yet; reading the legacy {input_path.name}")
    else:
        input_path = run.data_path
        print(f"Input: silver run={run.run_id}")
    df = pd.read_parquet(input_path)
    sets_run = latest_silver_run(table=SETS_TABLE)
    set_details = pd.read_parquet(sets_run.data_path) if sets_run else None
    print(
        f"Set details: {f'silver sets run={sets_run.run_id}' if sets_run else 'none (tracks only)'}"
    )
    previous = None if args.relayout else read_layout_state(PATHS.processed.web_layout_state)
    initial = {} if args.fresh_communities else initial_membership(previous)
    layout = StableCommunityLayout(previous)
    payload = build_web_graph(
        df,
        layout=layout,
        communities=lambda e, n: leiden_communities(e, n, initial=initial),
        set_details=set_details,
    )
    out = PATHS.processed.web_graph
    write_web_graph(payload, out)
    write_plays(build_plays(df), PATHS.processed.web_plays)
    write_sets(
        build_sets(df, set_details, (n["id"] for n in payload["nodes"])), PATHS.processed.web_sets
    )
    assert layout.state is not None
    write_layout_state(layout.state, PATHS.processed.web_layout_state)
    stability = stability_report(previous, layout.state)
    manifest = build_graph_manifest(
        payload,
        silver_run_id=run.run_id if run else None,
        sets_run_id=sets_run.run_id if sets_run else None,
        input_record=describe_input(input_path),
        fresh_communities=args.fresh_communities,
        relayout=args.relayout,
        stability=stability,
        revision=git_revision(),
    )
    PATHS.processed.web_graph_manifest.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    raw = out.read_bytes()
    print(
        f"Wrote {out} | graphVersion {payload['graphVersion']} | stats {payload['stats']} | "
        f"{len(raw) / 1e6:.2f} MB raw, {len(gzip.compress(raw)) / 1e6:.2f} MB gzip\n"
        f"Communities: {'fresh' if not initial else 'warm-started'} Leiden | "
        f"Layout: {stability}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
