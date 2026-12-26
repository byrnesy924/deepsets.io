"""Track string processor (src/scrapers/track_parser.py) against hand-labelled golden cases."""

import json
from pathlib import Path

import pandas as pd
import pytest

from src.scrapers.track_parser import parse_track, parse_tracklists, split_names

GOLDEN = json.loads(
    (Path(__file__).parent / "fixtures" / "scrapers" / "track_parser_golden.json").read_text(
        encoding="utf-8"
    )
)["cases"]
NO_SPLIT = ("Above & Beyond", "Chase & Status")


@pytest.mark.parametrize("case", GOLDEN, ids=[c["input"]["track_raw"][:50] for c in GOLDEN])
def test_golden(case):
    got = parse_track(**case["input"], no_split=NO_SPLIT).to_dict()
    wrong = {k: (got[k], v) for k, v in case["expected"].items() if got[k] != v}
    assert not wrong, f"(got, expected): {wrong}"


def test_split_names_keeps_protected_and_unspaced_names():
    assert split_names("Above & Beyond & X&G and Kool & The Gang", NO_SPLIT) == [
        "Above & Beyond",
        "X&G",
        "Kool & The Gang",
    ]
    assert split_names("  ") == []


def test_parse_tracklists_table():
    bronze = pd.DataFrame(
        [
            {
                "set_id": "s:1",
                "track_position": 1,
                "track_raw": "Rhyze - Free (Louie Vega Main Remix) [NURVOUS]",
                "artist_raw": "Rhyze",
                "remix_type_raw": "Main Remix",
                "label_raw": "NURVOUS",
                "id_status": "identified",
                "is_played_with": False,
            },
            {
                "set_id": "s:1",
                "track_position": 2,
                "track_raw": "ID - ID",
                "artist_raw": None,
                "remix_type_raw": None,
                "label_raw": None,
                "id_status": "full_id",
                "is_played_with": True,
            },
        ]
    )
    df = parse_tracklists(bronze)
    assert list(df["track_position"]) == [1, 2]
    assert df.loc[0, "remixers"] == ["Louie Vega"] and df.loc[0, "labels"] == ["NURVOUS"]
    assert df.loc[1, "title_is_id"] and df.loc[1, "is_played_with"]
    assert set(df["processor_version"]) == {df["processor_version"].iloc[0]}
