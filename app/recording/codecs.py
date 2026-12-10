"""Video codec secimi (gercek yazma denemesiyle), MP4 incelemesi ve dosya dogrulama."""
from __future__ import annotations

import logging
import os
import shutil
import struct
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class CodecChoice:
    name: str
    backend: int
    fourcc: str
    ext: str
    browser_compatible: bool  # H.264 MP4 -> Chrome/Edge/Safari/iPhone


# Oncelik sirasi: tarayici uyumlu H.264 once. Windows Media Foundation (MSMF) ek DLL gerektirmez.
CANDIDATES: Tuple[CodecChoice, ...] = (
    CodecChoice("h264-msmf", cv2.CAP_MSMF, "H264", ".mp4", True),
    CodecChoice("h264-ffmpeg", cv2.CAP_FFMPEG, "avc1", ".mp4", True),
    CodecChoice("mpeg4-ffmpeg", cv2.CAP_FFMPEG, "mp4v", ".mp4", False),
    CodecChoice("mjpeg-avi", cv2.CAP_FFMPEG, "MJPG", ".avi", False),
)


@dataclass
class ProbeResult:
    choice: Optional[CodecChoice]
    attempts: List[Dict[str, Any]] = field(default_factory=list)


def open_writer(choice: CodecChoice, path: Path, fps: float, size: Tuple[int, int]) -> cv2.VideoWriter:
    return cv2.VideoWriter(str(path), choice.backend, cv2.VideoWriter_fourcc(*choice.fourcc),
                           float(fps), (int(size[0]), int(size[1])))


def inspect_mp4(path: Path) -> Dict[str, Any]:
    """MP4 kutularini okuyarak gercek kapsayici/codec bilgisini cikarir (yeniden adlandirilmis AVI'yi yakalar)."""
    info: Dict[str, Any] = {"valid": False, "major_brand": None, "has_moov": False,
                            "moov_before_mdat": None, "video_codec": None}
    try:
        size = os.path.getsize(path)
        order: List[str] = []
        with open(path, "rb") as f:
            pos = 0
            while pos + 8 <= size:
                f.seek(pos)
                hdr = f.read(8)
                if len(hdr) < 8:
                    break
                box_size, box_type = struct.unpack(">I4s", hdr)
                header_len = 8
                if box_size == 1:
                    box_size = struct.unpack(">Q", f.read(8))[0]
                    header_len = 16
                elif box_size == 0:
                    box_size = size - pos
                if box_size < header_len:
                    break
                t = box_type.decode("latin1")
                order.append(t)
                if t == "ftyp":
                    info["major_brand"] = f.read(4).decode("latin1")
                elif t == "moov":
                    info["has_moov"] = True
                    if box_size <= 8 * 1024 * 1024:
                        f.seek(pos + header_len)
                        body = f.read(box_size - header_len)
                        for tag in (b"avc1", b"avc3", b"hvc1", b"hev1", b"mp4v", b"mjpg"):
                            if tag in body:
                                info["video_codec"] = tag.decode()
                                break
                pos += box_size
        if "moov" in order and "mdat" in order:
            info["moov_before_mdat"] = order.index("moov") < order.index("mdat")
        info["valid"] = "ftyp" in order and info["has_moov"]
    except OSError as exc:
        info["error"] = str(exc)
    return info


def verify_video(path: Path, min_frames: int = 1) -> Dict[str, Any]:
    """Dosyayi gercekten acip kare okuyabildigimizi dogrular."""
    res: Dict[str, Any] = {"ok": False, "frame_count": 0, "fps": 0.0, "width": 0, "height": 0,
                           "error": None}
    try:
        if not Path(path).is_file() or os.path.getsize(path) == 0:
            res["error"] = "dosya yok veya bos"
            return res
        cap = cv2.VideoCapture(str(path))
        try:
            if not cap.isOpened():
                res["error"] = "dosya acilamadi"
                return res
            res["frame_count"] = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
            res["fps"] = float(cap.get(cv2.CAP_PROP_FPS))
            res["width"] = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
            res["height"] = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
            ok, frame = cap.read()
            if not ok or frame is None:
                res["error"] = "ilk kare okunamadi"
                return res
            if res["frame_count"] < min_frames:
                res["error"] = f"kare sayisi yetersiz ({res['frame_count']})"
                return res
            res["ok"] = True
        finally:
            cap.release()
    except Exception as exc:  # noqa: BLE001
        res["error"] = f"{type(exc).__name__}: {exc}"
    return res


def probe(candidates: Sequence[CodecChoice] = CANDIDATES) -> ProbeResult:
    """Her adayi kucuk bir dosyaya yazip geri okuyarak dener; ilk gercekten calisani secer."""
    result = ProbeResult(choice=None)
    tmp = Path(tempfile.mkdtemp(prefix="vg_codec_"))
    try:
        rng = np.random.default_rng(7)
        base = rng.integers(0, 255, (240, 320, 3), dtype=np.uint8)
        frames = [np.roll(base, i * 4, axis=1) for i in range(12)]
        for cand in candidates:
            path = tmp / f"probe_{cand.name}{cand.ext}"
            attempt: Dict[str, Any] = {"codec": cand.name, "ok": False, "detail": ""}
            try:
                w = open_writer(cand, path, 15, (320, 240))
                if not w.isOpened():
                    attempt["detail"] = "yazici acilamadi"
                else:
                    for fr in frames:
                        w.write(fr)
                w.release()
                if not attempt["detail"]:
                    v = verify_video(path, min_frames=len(frames) // 2)
                    if not v["ok"]:
                        attempt["detail"] = f"dogrulama basarisiz: {v['error']}"
                    elif cand.ext == ".mp4":
                        m = inspect_mp4(path)
                        if not m["valid"]:
                            attempt["detail"] = "gecerli MP4 degil"
                        elif cand.browser_compatible and m["video_codec"] != "avc1":
                            attempt["detail"] = f"beklenen avc1, bulunan {m['video_codec']}"
                        else:
                            attempt["ok"] = True
                    else:
                        attempt["ok"] = True
            except Exception as exc:  # noqa: BLE001
                attempt["detail"] = f"{type(exc).__name__}: {exc}"
            result.attempts.append(attempt)
            if attempt["ok"]:
                result.choice = cand
                break
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if result.choice is None:
        log.error("Hicbir video codec calismadi: %s", result.attempts)
    else:
        log.info("Video codec: %s (tarayici uyumlu=%s)", result.choice.name,
                 result.choice.browser_compatible)
    return result
