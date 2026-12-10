"""MJPEG/yukleme olcumu (gercek olcum; tahmin yok). Kullanim:
  python scripts/measure_stream.py --base http://127.0.0.1:5071 --pw-file x.pw [--user tester] [--seconds 10] [--pid N]
Olcer: sayfa yukleme suresi (HTML+API), ilk kareye kadar gecen sure, goruntu FPS, bant genisligi, (--pid ile) sunucu CPU/RAM."""
import argparse, http.client, json, re, statistics, sys, time
from urllib.parse import urlsplit

ap = argparse.ArgumentParser()
ap.add_argument("--base", required=True); ap.add_argument("--pw-file", required=True)
ap.add_argument("--user", default="tester"); ap.add_argument("--seconds", type=float, default=10); ap.add_argument("--pid", type=int)
a = ap.parse_args()
u = urlsplit(a.base); pw = open(a.pw_file, encoding="utf-8-sig").read().strip()


def conn():
    return http.client.HTTPConnection(u.hostname, u.port, timeout=10)


def call(c, method, path, body=None, headers=None):
    t = time.perf_counter(); c.request(method, path, body=body, headers=headers or {}); r = c.getresponse(); data = r.read()
    return r, data, (time.perf_counter() - t) * 1000


c = conn(); r, d, _ = call(c, "GET", "/api/auth/session"); cookie = r.getheader("Set-Cookie").split(";")[0]; tok = json.loads(d)["data"]["csrf_token"]
r, d, _ = call(c, "POST", "/api/auth/login", json.dumps({"username": a.user, "password": pw}), {"Content-Type": "application/json", "X-CSRF-Token": tok, "Cookie": cookie})
assert r.status == 200, r.status
cookie = r.getheader("Set-Cookie").split(";")[0]; H = {"Cookie": cookie}
res = {}
# ilk sayfa: HTML + CSS/JS + ilk API cagrilari (sirali, tek baglanti: alt sinir)
t0 = time.perf_counter(); total = 0
r, d, _ = call(c, "GET", "/", headers=H); total += len(d)
for path in sorted(set(re.findall(r'(?:src|href)="(/static/[^"?]+)', d.decode()))):
    r, d2, _ = call(c, "GET", path, headers=H); total += len(d2)
for path in ("/api/auth/session", "/api/status", "/api/system", "/api/events?limit=20"):
    r, d2, _ = call(c, "GET", path, headers=H); total += len(d2)
res["ilk_sayfa_yukleme_ms (sirali, yerel)"] = round((time.perf_counter() - t0) * 1000); res["ilk_sayfa_bayt"] = total
# ilk kare + FPS + bant genisligi
proc = None
if a.pid:
    import psutil; proc = psutil.Process(a.pid); proc.cpu_percent(None)
s = conn(); t0 = time.perf_counter(); s.request("GET", "/api/stream", headers=H); r = s.getresponse()
buf = b""; frames = []; nbytes = 0; first = None; end = None
while True:
    chunk = r.read1(65536)
    if not chunk: break
    nbytes += len(chunk); buf += chunk
    while True:
        i = buf.find(b"--frame"); j = buf.find(b"--frame", i + 7) if i >= 0 else -1
        if i < 0 or j < 0: break
        frames.append(time.perf_counter()); buf = buf[j:]
        if first is None: first = frames[0] - t0; end = frames[0] + a.seconds
    if end and time.perf_counter() > end: break
s.close()
dur = frames[-1] - frames[0] if len(frames) > 1 else 0
gaps = [(frames[i + 1] - frames[i]) * 1000 for i in range(len(frames) - 1)]
res["ilk_kareye_kadar_ms"] = round(first * 1000)
res["mjpeg_fps (olculen)"] = round((len(frames) - 1) / dur, 2) if dur else None
res["kare_araligi_ms_medyan/p95"] = [round(statistics.median(gaps)), round(sorted(gaps)[int(len(gaps) * .95) - 1])] if gaps else None
res["bant_genisligi_kbit_s"] = round(nbytes * 8 / 1000 / (time.perf_counter() - t0 if not dur else dur + (frames[0] - t0)))
if proc:
    res["sunucu_cpu_%_(tum cekirdek, akis suresince)"] = proc.cpu_percent(None); res["sunucu_ram_MB"] = round(proc.memory_info().rss / 1e6)
print(json.dumps(res, ensure_ascii=False, indent=1))
