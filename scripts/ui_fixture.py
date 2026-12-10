"""TEST DUZENEGI (urun degil): arayuz testleri/ekran goruntuleri icin SENTETIK kamera + sentetik tohum verisiyle
gercek Flask uygulamasini calistirir. Gercek kamera/kisisel goruntu KULLANILMAZ; goruntu 'TEST PATTERN' desenidir.

  python scripts/ui_fixture.py --data <gecici klasor> --port 5071 [--empty] [--no-auth] [--password-file dosya]
Kontrol uclari (yalniz bu duzenekte, oturum gerektirir): /__fixture/camera?up=0|1  /__fixture/person?on=0|1
  /__fixture/fail_events?on=1  /__fixture/delay?ms=800
"""
import argparse
import random
import secrets
import shutil
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from flask import jsonify, request  # noqa: E402

from app.camera.base import CameraError, CameraSource  # noqa: E402
from app.config import Config  # noqa: E402
from app.detection.person_detector import Detection  # noqa: E402
from app.main import create_app  # noqa: E402
from app.recording.clip_writer import ClipWriter  # noqa: E402
from app.recording.codecs import probe  # noqa: E402
from app.recording.photo_recorder import PhotoRecorder  # noqa: E402

STATE = {"cam_up": True, "person": False, "fail_events": False, "delay_ms": 0}


def pattern(w=640, h=480, t=0.0, label="TEST PATTERN · SENTETIK"):
    img = np.zeros((h, w, 3), np.uint8)
    for y in range(h):  # koyu mavi dikey degrade
        img[y, :] = (int(26 + 18 * y / h), int(16 + 20 * y / h), int(10 + 12 * y / h))
    for x in range(0, w, 64):
        cv2.line(img, (x, 0), (x, h), (60, 48, 36), 1)
    for y in range(0, h, 64):
        cv2.line(img, (0, y), (w, y), (60, 48, 36), 1)
    cx = int(w / 2 + (w / 3) * np.sin(t * 0.9))
    cy = int(h / 2 + (h / 4) * np.cos(t * 0.7))
    cv2.circle(img, (cx, cy), 42, (250, 165, 96), 3, cv2.LINE_AA)
    cv2.circle(img, (cx, cy), 10, (250, 165, 96), -1, cv2.LINE_AA)
    cv2.putText(img, label, (24, h - 28), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (200, 200, 200), 1, cv2.LINE_AA)
    cv2.putText(img, time.strftime("%H:%M:%S"), (w - 150, 34), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (230, 230, 230), 1, cv2.LINE_AA)
    return img


class SynthCamera(CameraSource):
    name = "webcam:0"

    def __init__(self):
        self._open = False
        self._t0 = time.time()

    def open(self):
        if not STATE["cam_up"]:
            raise CameraError("kamera bulunamadi (test duzenegi: kamera kapali)")
        self._open = True

    def read(self):
        if not STATE["cam_up"] or not self._open:
            return False, None
        time.sleep(1 / 20)
        return True, pattern(t=time.time() - self._t0)

    def release(self):
        self._open = False

    def is_open(self):
        return self._open


class SynthDetector:
    device = "cpu"
    loaded = True

    def load(self):
        pass

    def detect(self, frame):
        return [Detection(200, 110, 440, 440, 0.91)] if STATE["person"] else []


def seed(app, cfg):
    """Sahte olay satirlari DEGIL: gercek codec ile uretilmis gercek video/foto dosyalari (sentetik goruntu)."""
    store = app.extensions["visionguard"]["store"]
    rng = random.Random(7)
    codec = probe().choice
    photos = PhotoRecorder(cfg.recordings_dir)
    now = datetime.now(timezone.utc)
    tmp = cfg.data_dir / "_seed"
    tmp.mkdir(exist_ok=True)
    done = []
    w = ClipWriter(tmp / ("base" + codec.ext), codec, 15, [], 500, lambda: (True, None), done.append)
    w.start()
    for i in range(90):
        w.offer(i / 15, pattern(320, 240, i / 15, "SENTETIK KLIP"))
    w.close(); w.join(30)
    base = done[0]
    plan = [(5, "COMPLETED", 2), (22, "COMPLETED", 1), (47, "COMPLETED", 3), (75, "COMPLETED", 1), (110, "COMPLETED", 1), (190, "INTERRUPTED", 1),
            (260, "COMPLETED", 2), (340, "FAILED", 1), (420, "PHOTO_ONLY", 1), (555, "COMPLETED", 1), (700, "PHOTO_ONLY", 1), (850, "COMPLETED", 1),
            (1100, "PHOTO_ONLY", 2), (1300, "COMPLETED", 1)]
    for n, (mins, status, persons) in enumerate(plan):
        when = now - timedelta(minutes=mins)
        frame = pattern(640, 480, n, "SENTETIK OLAY #%d" % (n + 1))
        cv2.rectangle(frame, (200, 110), (440, 440), (250, 165, 96), 2)
        photo = photos.save(frame, when.astimezone())
        conf = round(0.62 + rng.random() * 0.33, 3)
        if status == "PHOTO_ONLY":
            store.add_event(detected_at=when, person_count=persons, confidence=conf, photo_path=photo, camera_source="webcam:0")
            continue
        if status == "FAILED":
            store.create_event(detected_at=when, person_count=persons, confidence=conf, photo_path=photo, camera_source="webcam:0",
                               status="FAILED", error="Disk bos alani yetersiz: 1.20 GB kaldi (en az 2.00 GB gerekli)")
            continue
        eid = store.create_event(detected_at=when, person_count=persons, confidence=conf, photo_path=photo, camera_source="webcam:0")
        clips = 2 if n in (2, 6) else 1
        for ci in range(1, clips + 1):
            rel = "%s/videos/seed_%d_clip%02d%s" % (when.astimezone().strftime("%Y-%m-%d"), n, ci, codec.ext)
            dst = cfg.recordings_dir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(base.path, dst)
            start = when + timedelta(seconds=(ci - 1) * 40)
            cid = store.add_clip(event_id=eid, clip_index=ci, video_path=rel, start_time=start, fps=15, codec=codec.name)
            store.update_clip(cid, status=("INTERRUPTED" if status == "INTERRUPTED" else "COMPLETED"), verified=1, file_size=dst.stat().st_size,
                              end_time=(start + timedelta(seconds=base.video_seconds)).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
                              duration_seconds=base.video_seconds, width=base.width, height=base.height, browser_playable=int(base.browser_playable),
                              frames_written=base.frames_written, error=("Uygulama kapatildi" if status == "INTERRUPTED" else None))
        store.refresh_event(eid)
    shutil.rmtree(tmp, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--port", type=int, default=5071)
    ap.add_argument("--empty", action="store_true")
    ap.add_argument("--waitress", action="store_true", help="Waitress ile sun (varsayilan: Flask sunucusu)")
    ap.add_argument("--no-auth", action="store_true")
    ap.add_argument("--password-file")
    ap.add_argument("--dev-admin", action="store_true", help="admin kullanicisini create_dev_admin ile (parola degisimi zorunlu) olustur")
    a = ap.parse_args()
    data = Path(a.data)
    data.mkdir(parents=True, exist_ok=True)
    cfg = Config(data_dir=data, port=a.port, auth_required=not a.no_auth, min_free_gb=0.001, post_event_seconds=4,
                 pre_event_seconds=3, merge_window_seconds=6, reconnect_interval=1.0, session_idle_minutes=60)
    app = create_app(cfg, camera_factory=SynthCamera, detector=SynthDetector(), start_pipeline=False)
    vg = app.extensions["visionguard"]
    if not a.no_auth:
        pw = "Test-" + secrets.token_urlsafe(12) + "-9x"
        if a.dev_admin:
            vg["auth"].create_dev_admin(pw)
        else:
            vg["auth"].create_admin("tester", pw)
        if a.password_file:
            Path(a.password_file).write_text(pw, encoding="utf-8")
    if not a.empty:
        seed(app, cfg)

    @app.before_request
    def fixture_hooks():
        if request.path.startswith("/api/") and STATE["delay_ms"]:
            time.sleep(STATE["delay_ms"] / 1000)
        if STATE["fail_events"] and request.path.startswith("/api/events") and request.method == "GET":
            return jsonify({"ok": False, "error": {"code": "internal_error", "message": "Sunucu hatasi (test duzenegi)"}}), 500
        return None

    @app.get("/__fixture/<key>")
    def fixture_ctl(key):
        v = request.args
        if key == "camera": STATE["cam_up"] = v.get("up") != "0"
        elif key == "person": STATE["person"] = v.get("on") == "1"
        elif key == "fail_events": STATE["fail_events"] = v.get("on") == "1"
        elif key == "delay": STATE["delay_ms"] = int(v.get("ms", 0))
        else: return jsonify({"ok": False}), 404
        return jsonify({"ok": True, "state": STATE})

    vg["pipeline"].start()
    print("FIXTURE HAZIR http://127.0.0.1:%d" % a.port, flush=True)
    try:
        if a.waitress:
            from waitress import serve
            serve(app, host="127.0.0.1", port=a.port, threads=cfg.threads, connection_limit=100, channel_timeout=120, backlog=64)
        else:
            app.run(host="127.0.0.1", port=a.port, debug=False, use_reloader=False, threaded=True)
    finally:
        vg["pipeline"].stop()


if __name__ == "__main__":
    main()
