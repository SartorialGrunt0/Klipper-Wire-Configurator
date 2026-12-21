"""Unit tests for backend/services/macro_sim.py.

Geometry case tables mirror frontend/src/utils/macroDesigner.ts and the
frontend macroDesigner tests — macro_sim.py carries a SYNC WARNING docstring
saying a change in either file must be applied to the other, so keep both
sides identical.
"""
from __future__ import annotations

import pytest

from backend.services.macro_sim import (
    MOVE_PARAM_RE,
    MoveBounds,
    MoveTracker,
    NoGoZone,
    _line_segment_intersects_rect,
    find_path_zone_hit,
    find_zone_hit,
    is_point_in_move_bounds,
)


@pytest.fixture
def bounds() -> MoveBounds:
    return MoveBounds(
        min_x=0, max_x=200, min_y=0, max_y=200, min_z=0, max_z=200,
        zones=[
            NoGoZone(x=10, y=10, width=20, height=20),
            NoGoZone(x=100, y=100, width=10, height=10),
        ],
    )


@pytest.fixture
def empty_bounds() -> MoveBounds:
    return MoveBounds(min_x=0, max_x=200, min_y=0, max_y=200)


# ── is_point_in_move_bounds ────────────────────────────────────────────

@pytest.mark.parametrize(
    "x,y,expected",
    [
        (100, 100, True),
        (0, 0, True),
        (200, 200, True),
        (200.1, 100, False),
        (-1, 100, False),
        (100, -0.01, False),
        (100, 200.01, False),
    ],
)
def test_is_point_in_move_bounds(bounds, x, y, expected):
    assert is_point_in_move_bounds(bounds, x, y) is expected


# ── find_zone_hit ──────────────────────────────────────────────────────

def test_find_zone_hit_table(bounds):
    zone1, zone2 = bounds.zones
    assert find_zone_hit(bounds, 10, 10) is zone1
    assert find_zone_hit(bounds, 30, 30) is zone1
    assert find_zone_hit(bounds, 100, 100) is zone2
    assert find_zone_hit(bounds, 110, 110) is zone2
    assert find_zone_hit(bounds, 5, 5) is None
    assert find_zone_hit(bounds, 31, 20) is None
    assert find_zone_hit(bounds, 20, 31) is None


def test_find_zone_hit_without_zones(empty_bounds):
    assert find_zone_hit(empty_bounds, 10, 10) is None


# ── _line_segment_intersects_rect (Liang-Barsky) ───────────────────────

@pytest.mark.parametrize(
    "x1,y1,x2,y2,expected",
    [
        # horizontal crossing
        (0, 20, 40, 20, True),
        # horizontal miss below the zone
        (0, 5, 40, 5, False),
        # grazing the top edge (inclusive)
        (0, 30, 40, 30, True),
        # starts outside, ends inside
        (40, 20, 20, 20, True),
        # touches a corner exactly
        (0, 0, 10, 10, True),
        # diagonal miss (stops short of the corner)
        (0, 0, 9, 9, False),
        # parallel to an edge and outside it
        (0, 35, 40, 35, False),
        # parallel to a vertical edge and outside it
        (5, 0, 5, 40, False),
        # vertical segment through the zone
        (20, 0, 20, 40, True),
        # zero-length segment inside / outside
        (20, 20, 20, 20, True),
        (5, 5, 5, 5, False),
        # short diagonal starting outside
        (0, 0, 5, 5, False),
        # completely past the rect
        (95, 105, 120, 105, False),
    ],
)
def test_line_segment_intersects_rect(x1, y1, x2, y2, expected):
    assert _line_segment_intersects_rect(x1, y1, x2, y2, 10, 10, 20, 20) is expected


# ── find_path_zone_hit ─────────────────────────────────────────────────

def test_find_path_zone_hit_table(bounds):
    zone1, zone2 = bounds.zones
    assert find_path_zone_hit(bounds, 0, 20, 40, 20) is zone1
    assert find_path_zone_hit(bounds, 0, 5, 40, 5) is None
    assert find_path_zone_hit(bounds, 0, 30, 40, 30) is zone1
    assert find_path_zone_hit(bounds, 40, 20, 20, 20) is zone1
    assert find_path_zone_hit(bounds, 0, 0, 10, 10) is zone1
    assert find_path_zone_hit(bounds, 0, 0, 9, 9) is None
    assert find_path_zone_hit(bounds, 0, 35, 40, 35) is None
    assert find_path_zone_hit(bounds, 20, 0, 20, 40) is zone1
    assert find_path_zone_hit(bounds, 20, 20, 20, 20) is zone1
    assert find_path_zone_hit(bounds, 5, 5, 5, 5) is None
    assert find_path_zone_hit(bounds, 95, 105, 120, 105) is zone2
    assert find_path_zone_hit(bounds, 0, 0, 5, 5) is None


def test_find_path_zone_hit_without_zones(empty_bounds):
    assert find_path_zone_hit(empty_bounds, 0, 0, 100, 100) is None


# ── MoveTracker ────────────────────────────────────────────────────────

def test_move_tracker_absolute_mode_tracks_previous_position():
    tracker = MoveTracker()
    assert (tracker.x, tracker.y, tracker.z) == (None, None, None)
    assert tracker.absolute is True

    assert tracker.move(50, 60, 1) == (50, 60, 1)
    assert tracker.prev_x is None and tracker.prev_y is None

    assert tracker.move(x=80) == (80, 60, 1)
    assert (tracker.prev_x, tracker.prev_y) == (50, 60)


def test_move_tracker_relative_mode_and_unknown_start():
    tracker = MoveTracker()
    tracker.set_mode(False)
    assert tracker.absolute is False
    # Relative move from an unknown position treats the missing axis as 0.
    assert tracker.move(10, 20, 30) == (10, 20, 30)
    assert tracker.move(10, -5, 0.5) == (20, 15, 30.5)


def test_move_tracker_home_resets_position():
    tracker = MoveTracker()
    tracker.move(100, 120, 40)
    tracker.home()
    assert (tracker.x, tracker.y, tracker.z) == (0, 0, 0)


# ── MOVE_PARAM_RE ──────────────────────────────────────────────────────

@pytest.mark.parametrize(
    "line,expected",
    [
        ("G1 X200 Y10 Z0.4", [("X", "200"), ("Y", "10"), ("Z", "0.4")]),
        ("g1 x-5 y+3.25 z-0.5", [("x", "-5"), ("y", "+3.25"), ("z", "-0.5")]),
        ("M104 S200", []),
        ("G28", []),
    ],
)
def test_move_param_re(line, expected):
    assert [(m.group(1), m.group(2)) for m in MOVE_PARAM_RE.finditer(line)] == expected
