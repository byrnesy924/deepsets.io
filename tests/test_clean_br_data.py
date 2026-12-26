import matplotlib

matplotlib.use("Agg")

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import pytest  # noqa: E402

import src.clean_br_data as cbd  # noqa: E402
from src.utils.data_loading import ProjectPaths  # noqa: E402

# --- Issue 2: mojibake fixes -------------------------------------------------------------------


def test_mojibake_fixes_are_all_pairs():
    assert all(isinstance(fix, tuple) and len(fix) == 2 for fix in cbd.MOJIBAKE_FIXES)


def test_fix_mojibake_does_not_corrupt_later_fixes():
    result = cbd.fix_mojibake(pd.Series(["Ã‚me", "Ã…re:gone", "Ã…MRTÃœM", "Bicep"]))
    assert result.tolist() == ["Âme", "Åre:gone", "ÅMRTÜM", "Bicep"]


@pytest.mark.parametrize(
    ("broken", "fixed"),
    [
        ("Roman FlÃ¼gel", "Roman Flügel"),
        ("SabinÄ“", "Sabinē"),
        ("SNÃ˜W", "SNØW"),
        ("KornÃ©l KovÃ¡cs", "Kornél Kovács"),
        ("RÃ¸dhÃ¥d", "Rødhåd"),
        ("Î¼-Ziq", "Mu-Ziq"),  # repaired, then the hand fix spells it Mu-Ziq
        ("?-Ziq", "Mu-Ziq"),  # character already lost at scrape time: hand fix
        ("CHÅ\ufffdOPAK Z SÄ„SIEDÅ¹TWA", "CHŁOPAK Z SĄSIEDZTWA"),
    ],
)
def test_fix_mojibake_repairs_generically(broken, fixed):
    assert cbd.fix_mojibake(pd.Series([broken])).tolist() == [fixed]


@pytest.mark.parametrize("fine", ["Âme", "Beyoncé", "Rødhåd", "Ø [Phase]", "Bicep", "‘quoted’"])
def test_repair_mojibake_text_leaves_correct_text_alone(fine):
    assert cbd.repair_mojibake_text(fine) == fine


def test_repair_mojibake_text_handles_non_strings():
    assert pd.isna(cbd.repair_mojibake_text(np.nan))


# --- Issue 1: unknown placeholders become NaN ---------------------------------------------------


def test_null_unknown_names():
    series = pd.Series(["ID", "Id", "id", "?", "??", " ID ", "", "?ME", "Idris", "Who?", np.nan])
    result = cbd.null_unknown_names(series)
    assert result.isna().tolist() == [True] * 7 + [False, False, False, True]
    assert result.iloc[7:10].tolist() == ["?ME", "Idris", "Who?"]


def test_null_unknown_names_covers_unreleased_and_various():
    names = ["Unreleased", "Unknown Artist", "Various Artists", "various", "Untitled", "James iD"]
    result = cbd.null_unknown_names(pd.Series(names))
    assert result.isna().tolist() == [True] * 5 + [False]


def test_null_generic_remix_words():
    series = pd.Series(["Original", "extended club", "Radio", "VIP", "Ame", "Club Kid", np.nan])
    result = cbd.null_generic_remix_words(series)
    assert result.isna().tolist() == [True, True, True, True, False, False, True]


def test_null_unknown_names_all_nan_column():
    series = pd.Series([np.nan, np.nan])
    assert cbd.null_unknown_names(series).isna().all()


# --- Issue 3: splitting B2Bs / collabs ----------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Ben UFO and Joy Orbison", ["Ben UFO", "Joy Orbison"]),
        ("Ben UFO And Joy Orbison", ["Ben UFO", "Joy Orbison"]),
        ("Ben UFO b2B Joy Orbison", ["Ben UFO", "Joy Orbison"]),
        ("Ben UFO x Joy Orbison", ["Ben UFO", "Joy Orbison"]),
        ("A & B & C", ["A", "B", "C"]),
        ("Brandon", ["Brandon"]),
        ("Jamie Jones & The Martinez Brothers", ["Jamie Jones", "The Martinez Brothers"]),
        ("Tomaz vs. Filterheadz", ["Tomaz", "Filterheadz"]),
        ("Dean Chew ft. Kaye", ["Dean Chew", "Kaye"]),
        ("Carloh feat. Mar Amk", ["Carloh", "Mar Amk"]),
        ("Doja Cat; Crystal Waters", ["Doja Cat", "Crystal Waters"]),
        ("Dave + Sam", ["Dave", "Sam"]),
        ("Paramida / E-Talking", ["Paramida", "E-Talking"]),
        ("KI/KI", ["KI/KI"]),
        ("L+H", ["L+H"]),
    ],
)
def test_split_names(raw, expected):
    parts = cbd.split_names(pd.Series([raw]), "DJ")
    assert parts.iloc[0].dropna().tolist() == expected


def test_split_names_respects_no_split_list():
    series = pd.Series(["above & beyond & Bicep", "Chase & Status", np.nan])
    parts = cbd.split_names(series, "Artist", ["Above & Beyond", "Chase & Status"])
    assert list(parts.columns) == ["Artist0", "Artist1"]
    assert parts.iloc[0].tolist() == ["Above & Beyond", "Bicep"]
    assert parts.iloc[1].dropna().tolist() == ["Chase & Status"]
    assert parts.iloc[2].isna().all()


def test_split_names_protects_bands_only_when_listed():
    names = ["Echo & The Bunnymen", "Kool & The Gang"]
    protected = cbd.split_names(pd.Series(names), "A", names)
    assert protected.iloc[:, 0].tolist() == names
    assert protected.shape[1] == 1
    unprotected = cbd.split_names(pd.Series(["Echo & The Bunnymen"]), "A")
    assert unprotected.iloc[0].tolist() == ["Echo", "The Bunnymen"]


def test_split_names_all_nan():
    parts = cbd.split_names(pd.Series([np.nan, np.nan], dtype=object), "Featured")
    assert list(parts.columns) == ["Featured0"]
    assert parts.isna().all().all()


def test_shipped_no_split_list_protects_bands_and_splits_collabs():
    names = cbd.load_no_split_names()
    series = pd.Series(["Kool & The Gang", "Overmono & The Streets", "Florence + The Machine"])
    parts = cbd.split_names(series, "A", names)
    assert parts.iloc[0].dropna().tolist() == ["Kool & The Gang"]
    assert parts.iloc[1].dropna().tolist() == ["Overmono", "The Streets"]
    assert parts.iloc[2].dropna().tolist() == ["Florence + The Machine"]


# --- Remixers and featured artists ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("track", "expected"),
    [
        ("Euphoria (Boys Noize x MxM Remix)", "Boys Noize x MxM"),
        ("Culebra (Ezekiel VIP)", "Ezekiel"),
        ("Track (Mark Broom's Dub Mix)", "Mark Broom"),
        ("Track (Paul Mond Flip)", "Paul Mond"),
        ("Track (Kid Crème Vocal Mix)", "Kid Crème"),
        ("Track (Original Mix)", None),
        ("Track (Radio Edit)", None),
        ("Track (2009 Remaster)", None),
        ("Track (Live)", None),
        ("Track (Acappella)", None),
        ("Track Dubplate", None),
        ("Con Te Partirò (Into Your Hands, I Command My Body)", None),
        ("Down (Unreleased)", None),
        ("Hold On (DJ Nexus Dub House Mix)", "DJ Nexus"),
        ("Point Me 2 (D Bouyon) (Fendidarapper Remix)", "Fendidarapper"),
        ("A (X Remix) (Y Rework)", "X & Y"),
        ("Dubfire Anthem (Dubfire Remix)", "Dubfire"),
        (np.nan, None),
    ],
)
def test_extract_remixers(track, expected):
    result = cbd.extract_remixers(track)
    assert (pd.isna(result)) if expected is None else (result == expected)


@pytest.mark.parametrize(
    ("track", "expected"),
    [
        ("Carloh ft. Mar Amk - Allone", "Mar Amk"),
        (
            "Hundred Waters Feat. Chance The Rapper & Moses Sumney - Show Me Love",
            "Chance The Rapper & Moses Sumney",
        ),
        ("Artist - Title (feat. Someone)", "Someone"),
        ("Artist - Title", None),
        ("Draft Punk - Aftershow", None),  # "ft" inside a word is not a feature
        ("Title only (Remix)", None),
        (np.nan, None),
    ],
)
def test_extract_featured(track, expected):
    result = cbd.extract_featured(track)
    assert pd.isna(result) if expected is None else result == expected


# --- Issue 4: fuzzy merging ---------------------------------------------------------------------


def _pairs(rows):
    return pd.DataFrame(rows, columns=["Artist1", "Artist2", "StringSimilarity"])


def test_score_artist_pairs_is_case_insensitive_and_counts_each_pair_once():
    names = ["Bicep", "BICEP", "Joy Orbison", "Objekt"]
    pairs, hist, _ = cbd.score_artist_pairs(names, review_threshold=90, chunk_size=2)
    assert hist.sum() == len(names) * (len(names) - 1) // 2
    assert pairs[["Artist1", "Artist2"]].to_numpy().tolist() == [["Bicep", "BICEP"]]


def test_build_merge_map_chains_transitively_to_most_frequent():
    pairs = _pairs([("A", "B", 90), ("B", "C", 90), ("A", "C", 50)])
    counts = pd.Series({"A": 1, "B": 5, "C": 2})
    assert cbd.build_merge_map(pairs, counts, threshold=80) == {"A": "B", "C": "B"}


def test_build_merge_map_tie_breaks_alphabetically():
    pairs = _pairs([("Zed", "Zedd", 90)])
    counts = pd.Series({"Zed": 3, "Zedd": 3})
    assert cbd.build_merge_map(pairs, counts, threshold=80) == {"Zedd": "Zed"}


def test_build_merge_map_default_threshold_is_strict():
    # 83 is a typical false positive ("Billy Turner" / "Molly Turner")
    pairs = _pairs(
        [("Billy Turner", "Molly Turner", 83), ("Marlon Hoffstadt", "Marlon Hofstadt", 97)]
    )
    counts = pd.Series(
        {"Billy Turner": 2, "Molly Turner": 1, "Marlon Hoffstadt": 5, "Marlon Hofstadt": 1}
    )
    assert cbd.build_merge_map(pairs, counts) == {"Marlon Hofstadt": "Marlon Hoffstadt"}


def test_build_merge_map_min_length_blocks_short_names():
    pairs = _pairs([("Lens", "Lns", 99), ("Slowthai", "Slowthaii", 99)])
    counts = pd.Series({"Lens": 2, "Lns": 1, "Slowthai": 2, "Slowthaii": 1})
    assert cbd.build_merge_map(pairs, counts, min_length=8) == {"Slowthaii": "Slowthai"}


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("JAY-Z", "Jay Z"),
        ("Obi", "O.B.I."),
        ("Tabú", "Tabu"),
        ("Varg²", "Varg2"),
        ("Lucy", "L U C Y"),
    ],
)
def test_normalised_equal_pairs_links_cosmetic_variants(a, b):
    pairs = cbd.normalised_equal_pairs([a, b])
    assert pairs.to_numpy().tolist() == [[a, b, "always"]]


def test_normalised_equal_pairs_skips_short_and_distinct_names():
    names = ["A", "A-", "A$$", "Ø [Phase]", "Phase", "Ezekiel", "Ezekiel (MX)", "???", "??"]
    assert cbd.normalised_equal_pairs(names).empty


def test_build_merge_map_overrides():
    pairs = _pairs([("A", "B", 90), ("C", "D", 10)])
    counts = pd.Series({"A": 2, "B": 1, "C": 2, "D": 1})
    overrides = pd.DataFrame(
        [("A", "B", "never"), ("C", "D", "always")], columns=["artist_a", "artist_b", "action"]
    )
    assert cbd.build_merge_map(pairs, counts, overrides=overrides) == {"D": "C"}


def test_load_merge_overrides_from_json(tmp_path):
    path = tmp_path / "overrides.json"
    path.write_text('{"never": [["A", "B"]], "always": [["C", "D"]]}', encoding="utf-8")
    overrides = cbd.load_merge_overrides(path)
    assert overrides.to_numpy().tolist() == [["A", "B", "never"], ["C", "D", "always"]]


def test_load_merge_overrides_missing_file(tmp_path):
    assert cbd.load_merge_overrides(tmp_path / "missing.json").empty


def test_load_merge_overrides_rejects_unknown_action(tmp_path):
    path = tmp_path / "overrides.json"
    path.write_text('{"sometimes": [["A", "B"]]}', encoding="utf-8")
    with pytest.raises(ValueError, match="sometimes"):
        cbd.load_merge_overrides(path)


# --- Issue 5: clean_data runs without globals and doesn't mutate input --------------------------


@pytest.fixture
def tmp_paths(tmp_path, monkeypatch):
    paths = ProjectPaths(root=tmp_path)
    paths.processed.dir.mkdir(parents=True)
    monkeypatch.setattr(cbd, "PATHS", paths)
    return paths


def test_clean_data_end_to_end(tmp_paths):
    raw = pd.DataFrame(
        {
            "Number": ["1", "2", "3"],
            "DJ": ["Ben UFO and Joy Orbison", "Ben UFO and Joy Orbison", "Ã‚me"],
            "Artist": ["Bicep", "ID", "BICEP & Objekt"],
            "TrackName": ["Bicep - Glue", "ID - ID", "X - Track (Ame Remix)"],
            "Genre": [np.nan, np.nan, "Techno"],
            "Date": ["2020", "2020", "2021"],
        },
        index=[0, 0, 1],  # duplicate index, as produced by pd.concat in main.py
    )
    raw_copy = raw.copy()

    result = cbd.clean_data(raw, save_visualisation=False, no_split_names=[], merge_overrides=None)

    pd.testing.assert_frame_equal(raw, raw_copy)  # input untouched
    assert len(result) == 3  # no row multiplication from the duplicate index
    assert result.loc[0, ["DJ0", "DJ1"]].tolist() == ["Ben UFO", "Joy Orbison"]
    assert result.loc[2, "DJ0"] == "Âme"
    assert pd.isna(result.loc[1, "Artist0"]) and pd.isna(result.loc[1, "TrackName"])
    assert result.loc[2, "RemixOrEdit0"] == "Âme"  # "Ame" merged into the accented spelling
    assert len(set(result["Artist0"].dropna())) == 1  # Bicep / BICEP merged
    assert not (result == "").any().any()
    assert tmp_paths.processed.fuzzy_matching.exists()


def test_clean_data_uses_trusted_track_parses(tmp_paths):
    raw = pd.DataFrame(
        {
            "Number": [1, 2, 3, 4],
            "DJ": ["Ben UFO"] * 4,
            # "Simon & Garfunkel" would be split by the regex; the parser keeps it whole.
            "Artist": ["Simon & Garfunkel", "Rhyze", "Bicep & Objekt", "Kerri Chandler"],
            "TrackName": [
                "Simon & Garfunkel - Boxer",
                "Rhyze - Free (Louie Vega Main Remix)",
                "Bicep & Objekt - Glue",
                "Kerri Chandler - Rain",
            ],
            "Genre": [np.nan] * 4,
            "Date": ["2020"] * 4,
            "set_id": ["s"] * 4,  # bronze input: Number is the track_position
        }
    )
    parsed = pd.DataFrame(
        {
            "set_id": ["s"] * 3,
            "track_position": [1, 2, 3],
            "title": ["Boxer", "Free", "Glue"],
            "version_raw": [None, "Louie Vega Main Remix", None],
            "artists": [["Simon & Garfunkel"], np.array(["Rhyze"]), ["Bicep"]],
            "featured_artists": [[], ["Octahvia"], ["Objekt"]],
            "remixers": [[], ["Louie Vega"], []],
            "confidence": ["high", "medium", "low"],  # low: keep the regex result
        }
    )
    result = cbd.clean_data(
        raw, save_visualisation=False, no_split_names=[], merge_overrides=None, parsed_tracks=parsed
    )
    assert result.loc[0, "Artist0"] == "Simon & Garfunkel" and pd.isna(result.loc[0, "Artist1"])
    # Featured artists stay on the row for display but are not artist (node) columns.
    assert result.loc[1, "FeaturedArtists"] == "Octahvia"
    assert not result.filter(regex=cbd.ARTIST_COL_REGEX).isin(["Octahvia"]).any().any()
    assert result.loc[1, ["TrackName", "RemixOrEdit", "RemixOrEdit0"]].tolist() == [
        "Free (Louie Vega Main Remix)",
        "Louie Vega",
        "Louie Vega",
    ]
    assert result.loc[2, ["Artist0", "Artist1"]].tolist() == ["Bicep", "Objekt"]  # regex path
    assert pd.isna(result.loc[2, "FeaturedArtists"])  # low confidence: no parse used
    assert result.loc[3, "Artist0"] == "Kerri Chandler"  # no parse: regex path
    assert result["track_parse_confidence"].tolist()[:2] == ["high", "medium"]
    assert result["track_parse_confidence"].iloc[2:].isna().all()


def test_parsed_tracks_ignored_without_bronze_keys():
    df = pd.DataFrame({"Number": [1], "Artist0": ["A"], "TrackName": ["T"]})
    parsed = pd.DataFrame({"set_id": ["s"], "track_position": [1], "confidence": ["high"]})
    assert cbd.apply_parsed_tracks(df, parsed) is df
