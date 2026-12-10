import numpy as np
import pytest

from app.recording.clip_writer import FrameResampler
from app.recording.ring_buffer import FrameRingBuffer


def fr(n=1, h=24, w=32):
    return np.zeros((h, w, 3), np.uint8)


def test_ring_time_limit():
    b = FrameRingBuffer(max_seconds=5, max_bytes=10**9)
    for i in range(300):  # 30 sn @10 fps
        b.push(i / 10, fr())
    s = b.stats()
    assert s["seconds"] <= 5.0 and 50 <= s["frames"] <= 52
    assert b.snapshot(0)[0][0] >= 24.9 - 1e-9


def test_ring_memory_limit_evicts_oldest():
    frame = fr()
    b = FrameRingBuffer(max_seconds=1000, max_bytes=frame.nbytes * 10)
    for i in range(100):
        b.push(float(i), fr())
    s = b.stats()
    assert s["frames"] == 10 and s["bytes"] <= frame.nbytes * 10 and s["evicted_by_bytes"] == 90
    assert b.snapshot(0)[0][0] == 90.0  # en yeniler kaldi


def test_ring_time_based_independent_of_fps():
    # FPS degisse de ayni gercek sure tutulur (kare sayisi degil sure bazli)
    for fps in (5, 15, 30):
        b = FrameRingBuffer(max_seconds=5, max_bytes=10**9)
        for i in range(fps * 20):
            b.push(i / fps, fr())
        assert abs(b.stats()["seconds"] - 5.0) <= 1 / fps + 1e-9
        assert abs(b.fps() - fps) < 0.5


def test_ring_clear_and_fps_empty():
    b = FrameRingBuffer(5, 10**9)
    assert b.fps() == 0.0
    b.push(0.0, fr())
    b.clear()
    assert b.stats()["frames"] == 0 and b.stats()["bytes"] == 0


def _run(rs, ts_list):
    out = []
    for i, t in enumerate(ts_list):
        out += rs.feed(t, i)  # kare yerine sayac: kimlik takibi icin
    out += rs.flush()
    return out


def test_resampler_downsamples_fast_camera_and_keeps_duration():
    rs = FrameResampler(15)
    out = _run(rs, [i / 30 for i in range(91)])  # 3 sn @30 fps
    assert abs(len(out) / 15 - 3.0) <= 1 / 15 + 1e-9
    assert rs.dropped >= 40 and rs.duplicated == 0


def test_resampler_duplicates_for_slow_camera_without_stretching_time():
    rs = FrameResampler(15)
    out = _run(rs, [i / 5 for i in range(21)])  # 4 sn @5 fps
    assert abs(len(out) / 15 - 4.0) <= 1 / 15 + 1e-9
    assert rs.duplicated >= 38 and rs.dropped == 0


def test_resampler_irregular_timestamps_real_duration():
    rng = np.random.default_rng(3)
    ts, t = [], 0.0
    while t < 5.0:
        ts.append(t)
        t += rng.uniform(0.02, 0.12)  # dalgalanan FPS
    rs = FrameResampler(15)
    out = _run(rs, ts)
    assert abs(len(out) / 15 - (ts[-1] - ts[0])) <= 2 / 15


def test_resampler_single_frame():
    rs = FrameResampler(15)
    assert len(_run(rs, [0.0])) == 1


def test_resampler_counts_use_frame_sequence_not_object_identity():
    # Ayni boyutlu kareler GC sonrasi ayni id() alabilir; sayaclar buna bagli olmamali.
    rs = FrameResampler(2)
    for i in range(16):  # 1 fps kamera, 2 fps video: her kare tam 2 kez yazilir
        rs.feed(float(i), np.zeros((4, 4, 3), np.uint8))
    rs.flush()
    assert rs.dropped == 0 and rs.duplicated == rs.written - rs.received
