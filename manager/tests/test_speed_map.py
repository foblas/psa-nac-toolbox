"""tools/make_speed_map.py and tools/speed_map.py: limits, the file and the matcher."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import make_speed_map as make  # noqa: E402
import speed_map as fmt  # noqa: E402

LAT, LON = 47.5, 19.1


def road(**tags):
    tags.setdefault("highway", "residential")
    return make.road_of({k.replace("__", ":"): v for k, v in tags.items()})


def at(east, north):
    """(lon, lat) that many metres from LAT, LON."""
    return LON + east / 75208, LAT + north / 111320


def build(*roads):
    w = make.Writer()
    for pts, tags in roads:
        w.add([at(*p) for p in pts], road(**tags))
    return w.data("test", 20261216)


def match(data, east, north, heading=None, **kw):
    lon, lat = at(east, north)
    return fmt.SpeedMap(data).match(lat, lon, heading, **kw)


@pytest.mark.parametrize("value, kmh", [
    ("50", 50), ("30 mph", 48), ("50 km/h", 50), ("none", fmt.NO_LIMIT), ("HU:urban", 50),
    ("HU:zone:30", 30), ("HU:zone30", 30), ("DE:motorway", fmt.NO_LIMIT), ("XX:urban", 0),
    ("signals", 0), ("walk", 0), ("50;30", 0), ("", 0), (None, 0), ("0", 0), ("999", 0),
])
def test_parse_limit(value, kmh):
    assert make.parse_limit(value) == kmh


def test_limits_by_direction_and_zone():
    assert make.limits({"maxspeed": "50", "maxspeed:backward": "30"}) == (50, 30)
    assert make.limits({"source:maxspeed": "HU:rural"}) == (90, 90)
    assert make.limits({"maxspeed": "70", "source:maxspeed": "HU:rural"}) == (70, 70)
    assert make.limits({"source:maxspeed": "sign"}) == (0, 0)


def test_roads_a_car_does_not_use_are_left_out():
    assert road(highway="footway") is None
    assert road(highway="service", service="driveway") is None
    assert road(access="private") is None
    assert road(access="no", motor_vehicle="yes") is not None


def test_reversed_oneway_is_turned_round():
    data = build(([(0, 0), (0, 200)], dict(name="A", oneway="-1", maxspeed__backward="30", maxspeed__forward="50")))
    assert match(data, 0, 100, 180).limit == 30
    assert match(data, 0, 100, 0) is None


def test_limit_follows_the_direction():
    data = build(([(0, 0), (0, 200)], dict(name="A", maxspeed__forward="50", maxspeed__backward="30")))
    assert match(data, 3, 100, 5).limit == 50
    assert match(data, 3, 100, 185).limit == 30


def test_road_without_a_limit_does_not_borrow_its_neighbours():
    data = build(([(0, 0), (0, 200)], dict(name="A")),
                 ([(25, 0), (25, 200)], dict(name="B", maxspeed="70")))
    hit = match(data, 4, 100, 0)
    assert (hit.name, hit.limit) == ("A", fmt.UNKNOWN)


def test_crossing_street_does_not_win():
    data = build(([(0, -200), (0, 200)], dict(name="A", maxspeed="50")),
                 ([(-200, 0), (200, 0)], dict(name="B", maxspeed="30")))
    assert match(data, 5, 1, 0).name == "A"
    assert match(data, 5, 1, 90).name == "B"
    assert match(data, 5, 1, None, previous="A").name == "A"


def test_long_road_is_found_in_every_cell_and_across_borders():
    data = build(([(-30000, -20000), (30000, 20000)], dict(name="Long", maxspeed="90")))
    for k in range(-95, 96):
        hit = match(data, 300 * k, 200 * k, 56)
        assert hit and hit.limit == 90 and hit.distance < 6


def test_bends_survive_simplifying():
    data = build(([(0, 0), (50, 1), (100, 0), (100, 100)], dict(name="A", maxspeed="50")))
    assert match(data, 100, 60, 0).distance < 3
    assert match(data, 50, 0, 90).distance < 3


def test_outside_the_map():
    data = build(([(0, 0), (0, 200)], dict(name="A")))
    assert match(data, 500000, 0) is None
    assert match(data, -500000, 0) is None


def test_damaged_files_are_refused():
    data = build(([(0, 0), (0, 200)], dict(name="Ő utca", maxspeed="50")))
    good = fmt.SpeedMap(data)
    assert (good.region, good.date, good.nroads) == ("test", 20261216, 1)
    assert good.road(0)[0] == "Ő utca"
    for bad in (b"", data[:50], data[:-1], b"X" + data[1:], data[:-5] + b"?" + data[-4:]):
        with pytest.raises(fmt.BadMap):
            fmt.SpeedMap(bad)


def test_find_region():
    known = {"hungary": {"id": "hungary", "name": "Hungary", "iso3166-1:alpha2": ["HU"]},
             "bayern": {"id": "bayern", "name": "Bayern"}}
    assert make.find_region("Hungary", known)["id"] == "hungary"
    assert make.find_region("hu", known)["id"] == "hungary"
    with pytest.raises(make.MapError, match="did you mean: bayern"):
        make.find_region("bay", known)
