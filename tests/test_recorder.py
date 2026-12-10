import re
from datetime import datetime

import numpy as np

from app.recording.photo_recorder import CooldownGate, PhotoRecorder, resolve_safe_path


def test_filename_format():
    rel = PhotoRecorder.build_relative_path(datetime(2026, 11, 18, 15, 45, 30, 123456))
    assert rel == "2026-11-18/person_2026-11-18_15-45-30_123456.jpg"
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}/person_\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}_\d{6}\.jpg", rel)


def test_save_creates_file_in_date_dir(tmp_path):
    rec = PhotoRecorder(tmp_path)
    rel = rec.save(np.zeros((20, 20, 3), np.uint8), datetime(2026, 1, 2, 3, 4, 5, 6))
    assert rel and (tmp_path / "2026-01-02").is_dir()
    assert (tmp_path / rel).stat().st_size > 0


def test_save_failure_returns_none_not_raise(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    assert PhotoRecorder(blocker).save(np.zeros((5, 5, 3), np.uint8), datetime.now()) is None


def test_cooldown_gate():
    t = [100.0]
    g = CooldownGate(15, clock=lambda: t[0])
    assert g.try_acquire() is True
    t[0] += 14.9
    assert g.try_acquire() is False
    t[0] += 0.2
    assert g.try_acquire() is True


def test_cooldown_rollback_allows_retry():
    t = [0.0]
    g = CooldownGate(15, clock=lambda: t[0])
    assert g.try_acquire()
    g.rollback()
    assert g.try_acquire()


def test_zero_cooldown_always_allows():
    g = CooldownGate(0)
    assert g.try_acquire() and g.try_acquire()


def test_resolve_safe_path(tmp_path):
    (tmp_path / "d").mkdir()
    f = tmp_path / "d" / "a.jpg"
    f.write_bytes(b"x")
    secret = tmp_path / "secret.txt"
    secret.write_text("s")
    base = tmp_path / "d"
    assert resolve_safe_path(base, "a.jpg") == f.resolve()
    assert resolve_safe_path(base, "../secret.txt") is None
    assert resolve_safe_path(base, "..\\secret.txt") is None
    assert resolve_safe_path(base, str(secret)) is None
    assert resolve_safe_path(base, "") is None
    assert resolve_safe_path(base, "yok.jpg") is None
    assert resolve_safe_path(base, "a\x00.jpg") is None
