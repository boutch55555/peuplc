"""Unit tests for the generic SimpleTracker.

Pure-Python: no cv2, no torch, no GPU.
"""

from __future__ import annotations

from ppl_counter.tracking import Observation, SimpleTracker, _iou


def test_iou_perfect_overlap() -> None:
    assert _iou(0, 0, 10, 10, 0, 0, 10, 10) == 1.0


def test_iou_no_overlap() -> None:
    assert _iou(0, 0, 10, 10, 20, 20, 30, 30) == 0.0


def test_iou_half_overlap() -> None:
    # Two 10x10 boxes shifted by 5 along x: intersection 5x10=50, union=150.
    assert _iou(0, 0, 10, 10, 5, 0, 15, 10) == 50 / 150


def test_iou_gating_blocks_geometrically_unrelated_match() -> None:
    """Two close centroids but disjoint bboxes must NOT be matched.

    This is the failure mode that motivated the IoU gate: a track for a big
    blob (group of people) gets reassigned to a smaller, disjoint blob that
    happens to have a centroid nearby.
    """
    tracker = SimpleTracker(
        min_hits_to_confirm=1, max_match_distance_px=200, min_iou=0.1
    )
    # Track 1: big bbox centered at (100, 100).
    tracker.update([Observation(x1=50, y1=50, x2=150, y2=150)])
    # New observation: small bbox centered at (160, 100), close in centroid
    # distance (60 px), but the bbox does NOT overlap. Must be a new track.
    out = tracker.update([Observation(x1=155, y1=95, x2=165, y2=105)])
    ids = {d.track_id for d in out}
    assert 2 in ids
    assert 1 not in ids  # original track didn't match the disjoint bbox


def _obs(x: float, y: float, w: float = 20, h: float = 40) -> Observation:
    """Shortcut: build an observation centered at (x, y) of size w x h."""
    return Observation(x1=x - w / 2, y1=y - h / 2, x2=x + w / 2, y2=y + h / 2)


def test_new_track_is_not_emitted_until_confirmed() -> None:
    tracker = SimpleTracker(min_hits_to_confirm=3)
    out = tracker.update([_obs(100, 100)])
    assert out == []  # unconfirmed
    out = tracker.update([_obs(102, 101)])
    assert out == []  # still unconfirmed (2 hits)
    out = tracker.update([_obs(104, 102)])
    assert len(out) == 1  # 3 hits -> emitted
    assert out[0].track_id == 1


def test_stable_id_for_moving_observation() -> None:
    tracker = SimpleTracker(min_hits_to_confirm=1)
    ids = []
    for x in range(100, 200, 5):
        out = tracker.update([_obs(x, 100)])
        assert len(out) == 1
        ids.append(out[0].track_id)
    assert len(set(ids)) == 1  # one track throughout


def test_two_far_observations_get_different_ids() -> None:
    tracker = SimpleTracker(min_hits_to_confirm=1, max_match_distance_px=50)
    out = tracker.update([_obs(100, 100), _obs(400, 100)])
    assert {d.track_id for d in out} == {1, 2}


def test_global_matching_does_not_let_first_track_steal_only_candidate() -> None:
    """The lowest-cost pair must win even when its track was created second.

    Track 1 can match either observation but slightly prefers x=14. Track 2
    can only match x=14 and is a much better fit there. A per-track greedy
    loop assigns x=14 to track 1 and loses track 2; global greedy preserves
    both identities.
    """
    tracker = SimpleTracker(
        min_hits_to_confirm=2,
        max_match_distance_px=10,
        min_iou=0.0,
    )
    tracker.update([_obs(10, 100, w=2), _obs(15, 100, w=2)])
    out = tracker.update([_obs(14, 100, w=2), _obs(5, 100, w=2)])
    assert {d.track_id for d in out} == {1, 2}
    by_id = {d.track_id: (d.x1 + d.x2) / 2 for d in out}
    assert by_id == {1: 5.0, 2: 14.0}


def test_observation_outside_match_distance_starts_new_track() -> None:
    tracker = SimpleTracker(min_hits_to_confirm=1, max_match_distance_px=30)
    out = tracker.update([_obs(100, 100)])
    assert out[0].track_id == 1
    # Next observation is far away -> shouldn't match track 1.
    out = tracker.update([_obs(400, 400)])
    ids = {d.track_id for d in out}
    # Track 1 is now miss=1 (won't be emitted), track 2 is new (and immediate).
    assert 2 in ids
    assert 1 not in ids


def test_track_dropped_after_max_miss() -> None:
    tracker = SimpleTracker(min_hits_to_confirm=1, max_miss_frames=2)
    tracker.update([_obs(100, 100)])
    for _ in range(5):
        tracker.update([])  # no observations
    # The original track should be gone; a brand new obs gets id 2.
    out = tracker.update([_obs(100, 100)])
    assert out[0].track_id == 2


def test_does_not_emit_missing_track_this_frame() -> None:
    """Confirmed tracks that don't match this frame are not emitted."""
    tracker = SimpleTracker(min_hits_to_confirm=1, max_match_distance_px=10)
    tracker.update([_obs(100, 100), _obs(200, 200)])
    out = tracker.update([_obs(100, 100)])  # only track 1 matches
    assert len(out) == 1
    assert out[0].track_id == 1


def test_ids_are_sequential() -> None:
    tracker = SimpleTracker(min_hits_to_confirm=1, max_match_distance_px=10)
    out = tracker.update([_obs(0, 0), _obs(100, 0), _obs(200, 0)])
    assert sorted(d.track_id for d in out) == [1, 2, 3]


def test_reset_clears_state() -> None:
    tracker = SimpleTracker(min_hits_to_confirm=1)
    tracker.update([_obs(100, 100)])
    tracker.reset()
    out = tracker.update([_obs(100, 100)])
    assert out[0].track_id == 1
