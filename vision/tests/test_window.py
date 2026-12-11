from datetime import datetime, timezone

import numpy as np

from app.detect import Box
from app.main import WindowResult, cleanup_crops


def frame():
    return np.zeros((960, 1280, 3), dtype=np.uint8)


def test_window_tracks_max_count_and_spaced_crops():
    w = WindowResult()
    w.add(frame(), [], 0.0)
    assert w.max_count == 0 and w.first_at is None
    w.add(frame(), [Box(0, 0, 100, 100, 0.6)], 1.0)
    w.add(frame(), [Box(0, 0, 100, 100, 0.9), Box(200, 0, 300, 100, 0.7)], 2.0)  # < 3 dtk: tanpa crop baru
    w.add(frame(), [Box(0, 0, 100, 100, 0.8)], 5.0)
    assert w.max_count == 2
    assert w.max_conf == 0.9
    assert len(w.crops) == 2
    assert w.crops[0][0] >= w.crops[1][0]


def test_cleanup_removes_only_old_day_folders(tmp_path):
    (tmp_path / "feeder-1" / "2026-09-01").mkdir(parents=True)
    (tmp_path / "feeder-1" / "2026-12-10").mkdir(parents=True)
    (tmp_path / "feeder-1" / "catatan").mkdir(parents=True)
    n = cleanup_crops(tmp_path, 60, now=datetime(2026, 12, 11, tzinfo=timezone.utc))
    assert n == 1
    assert not (tmp_path / "feeder-1" / "2026-09-01").exists()
    assert (tmp_path / "feeder-1" / "2026-12-10").exists()
    assert (tmp_path / "feeder-1" / "catatan").exists()


def test_frame_filter_matches_css_rotation():
    from app.main import frame_filter

    assert frame_filter(-90) == ("scale=1280:960,transpose=2", 960, 1280)
    assert frame_filter(90) == ("scale=1280:960,transpose=1", 960, 1280)
    assert frame_filter(180)[1:] == (1280, 960)
    assert frame_filter(0) == ("scale=1280:960", 1280, 960)
