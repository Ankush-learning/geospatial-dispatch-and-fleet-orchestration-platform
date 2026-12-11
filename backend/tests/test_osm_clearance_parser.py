"""
Unit tests for OSM physical road restriction parsing (maxheight, maxwidth,
maxweight, oneway directionality including oneway=-1).
"""
import pytest

from app.services.routing.graph_builder import (
    parse_osm_length_m,
    parse_osm_oneway,
    parse_osm_weight_t,
)


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("4.2", 4.2),
        ("4.2m", 4.2),
        ("4.2 m", 4.2),
        ("3.8 meters", 3.8),
        ("12'6\"", 3.81),
        ("14'", 4.267),
        ("14 ft", 4.267),
        ("none", None),
        ("default", None),
        ("unsigned", None),
        ("below_default", None),
        ("", None),
        (None, None),
        ("invalid_tag", None),
        ("-3.0", None),
    ],
)
def test_parse_osm_length_m(raw, expected):
    assert parse_osm_length_m(raw) == expected


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("7.5", 7.5),
        ("7.5t", 7.5),
        ("12 tons", 12.0),
        ("3500kg", 3.5),
        ("3500 kg", 3.5),
        ("none", None),
        ("default", None),
        (None, None),
        ("heavy", None),
    ],
)
def test_parse_osm_weight_t(raw, expected):
    assert parse_osm_weight_t(raw) == expected


@pytest.mark.parametrize(
    "oneway,junction,expected",
    [
        ("yes", None, "FORWARD"),
        ("1", None, "FORWARD"),
        ("true", None, "FORWARD"),
        ("-1", None, "REVERSE"),
        ("reverse", None, "REVERSE"),
        ("no", None, "BIDIRECTIONAL"),
        (None, None, "BIDIRECTIONAL"),
        (None, "roundabout", "FORWARD"),
    ],
)
def test_parse_osm_oneway(oneway, junction, expected):
    assert parse_osm_oneway(oneway, junction) == expected
