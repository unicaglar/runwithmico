"""Koşu videosuna Strava verisiyle animasyonlu katman ekler (RunCut tarzı "recap").

  python3 yayinci/veri_animasyonu.py VERI.json GIRIS.mp4 CIKIS.mp4 [--bitis SN] [--baslik "AKŞAM TEMPO"]

VERI.json: Strava akışları {"time","distance","heart_rate","velocity_smooth","location"} (+ isteğe bağlı "yer").
Videonun süresi koşunun tamamına yayılır: video ilerledikçe mesafe, tempo, nabız ve süre akar,
rota üzerinde nokta ilerler, tempo grafiği çizilir. --bitis verilirse katman o saniyede kaybolur
(ör. videonun sonunda zaten Strava özeti varsa).

Gereken: Pillow, ffmpeg; yayinci/fontlar/ altında Anton ve IBM Plex Mono.
"""
import sys, os, json, math, argparse, subprocess, bisect
from PIL import Image, ImageDraw, ImageFont, ImageFilter

W, H, FPS = 1080, 1920, 30
HERE = os.path.dirname(os.path.abspath(__file__))
FONT = os.path.join(HERE, "fontlar")
OR = (255, 106, 26); WH = (255, 255, 255)

def f(name, size): return ImageFont.truetype(os.path.join(FONT, name), size)

def interp(xs, ys, x):
    i = bisect.bisect_left(xs, x)
    if i <= 0: return ys[0]
    if i >= len(xs): return ys[-1]
    a = (x - xs[i - 1]) / (xs[i] - xs[i - 1] or 1)
    return ys[i - 1] + (ys[i] - ys[i - 1]) * a

def smooth(v, k=3):
    return [sum(v[max(0, i - k):i + k + 1]) / len(v[max(0, i - k):i + k + 1]) for i in range(len(v))]

def mmss(sec, hours=False):
    sec = int(round(sec)); h, m, s = sec // 3600, sec % 3600 // 60, sec % 60
    return f"{h}:{m:02d}:{s:02d}" if hours or h else f"{m}:{s:02d}"

class Katman:
    def __init__(self, d, baslik, patika=False, tirmanis_toplam=None):
        self.t = d["time"]; self.dist = d["distance"]; self.hr = d.get("heart_rate") or []
        self.v = smooth(d["velocity_smooth"], 3); self.baslik = baslik; self.yer = d.get("yer", "")
        # patika modu: tempo yerine birikimli tırmanış, grafikte yükselti profili
        self.patika = patika and bool(d.get("altitude"))
        if self.patika:
            alt = smooth(d["altitude"], 2); g = [0.0]
            for i in range(1, len(alt)): g.append(g[-1] + max(0.0, alt[i] - alt[i - 1]))
            k = (tirmanis_toplam / g[-1]) if tirmanis_toplam and g[-1] else 1.0   # Strava'nın toplamıyla eşitle
            self.gain = [x * k for x in g]; self.alt = alt
        self.T = self.t[-1]
        # rota → harita kutusu
        loc = d["location"]; lat0 = sum(a for a, _ in loc) / len(loc); k = math.cos(math.radians(lat0))
        xs = [b * k for _, b in loc]; ys = [-a for a, _ in loc]
        self.box = (720, 250, 300, 380)   # x, y, w, h  (sağ üst, Reels arayüzünün altında)
        bx, by, bw, bh = self.box; pad = 34
        sc = min((bw - 2 * pad) / ((max(xs) - min(xs)) or 1e-9), (bh - 2 * pad) / ((max(ys) - min(ys)) or 1e-9))
        ox = bx + (bw - (max(xs) - min(xs)) * sc) / 2; oy = by + (bh - (max(ys) - min(ys)) * sc) / 2
        self.route = [(ox + (x - min(xs)) * sc, oy + (y - min(ys)) * sc) for x, y in zip(xs, ys)]
        # tempo grafiği (hız → yükseklik)
        self.gx, self.gy, self.gw, self.gh = 60, 1515, 600, 80
        gser = self.alt if self.patika else self.v
        vmin, vmax = min(gser[1:]), max(gser)
        self.gpts = [(self.gx + self.gw * tt / self.T, self.gy + self.gh - self.gh * (vv - vmin) / ((vmax - vmin) or 1))
                     for tt, vv in zip(self.t, gser)]
        self.static = self._static()

    def _static(self):
        im = Image.new("RGBA", (W, H), (0, 0, 0, 0)); d = ImageDraw.Draw(im)
        # alt geçiş gölgesi
        g = Image.new("L", (1, H), 0)
        for y in range(H):
            a = 0 if y < 1050 else min(200, int((y - 1050) / 470 * 200))
            g.putpixel((0, y), a)
        im.paste(Image.new("RGBA", (W, H), (0, 0, 0, 255)), (0, 0), g.resize((W, H)))
        # harita kutusu
        bx, by, bw, bh = self.box
        d.rounded_rectangle((bx, by, bx + bw, by + bh), 26, fill=(10, 10, 12, 150), outline=(255, 255, 255, 60), width=2)
        d.line(self.route, fill=(255, 255, 255, 90), width=7, joint="curve")
        # başlık etiketi
        d.text((60, 1120), f"{self.yer} · {self.baslik}".strip(" ·").upper(), font=f("IBMPlexMono-Bold.ttf", 30), fill=(255, 255, 255, 215))
        d.line(self.gpts, fill=(255, 255, 255, 70), width=4)
        return im

    def frame(self, u, alpha=1.0):
        """u: 0..1 ilerleme"""
        im = self.static.copy(); d = ImageDraw.Draw(im)
        at = u * self.T; i = max(1, bisect.bisect_left(self.t, at))
        dist = interp(self.t, self.dist, at); v = interp(self.t, self.v, at)
        hr = interp(self.t, self.hr, at) if self.hr else None
        # rota ilerlemesi
        n = len(self.route); fi = u * (n - 1); k = int(fi); a = fi - k
        pts = self.route[:k + 1]
        if k + 1 < n:
            p, q = self.route[k], self.route[k + 1]; cur = (p[0] + (q[0] - p[0]) * a, p[1] + (q[1] - p[1]) * a); pts = pts + [cur]
        else: cur = self.route[-1]
        if len(pts) > 1: d.line(pts, fill=OR + (255,), width=8, joint="curve")
        glow = Image.new("RGBA", (W, H), (0, 0, 0, 0)); gd = ImageDraw.Draw(glow)
        gd.ellipse((cur[0] - 26, cur[1] - 26, cur[0] + 26, cur[1] + 26), fill=OR + (150,))
        im.alpha_composite(glow.filter(ImageFilter.GaussianBlur(10)))
        d.ellipse((cur[0] - 12, cur[1] - 12, cur[0] + 12, cur[1] + 12), fill=WH + (255,), outline=OR + (255,), width=5)
        # tempo grafiği ilerlemesi
        gp = [p for p in self.gpts if p[0] <= self.gx + self.gw * u]
        if len(gp) > 1: d.line(gp, fill=OR + (255,), width=5)
        cx = self.gx + self.gw * u; cy = interp([p[0] for p in self.gpts], [p[1] for p in self.gpts], cx)
        d.ellipse((cx - 9, cy - 9, cx + 9, cy + 9), fill=WH + (255,))
        # büyük mesafe
        km = f"{math.floor(dist / 10) / 100:.2f}".replace(".", ",")   # Strava gibi aşağı kes
        d.text((54, 1150), km, font=f("Anton-Regular.ttf", 210), fill=WH + (255,))
        kw = d.textlength(km, font=f("Anton-Regular.ttf", 210))
        d.text((54 + kw + 18, 1290), "KM", font=f("Anton-Regular.ttf", 64), fill=OR + (255,))
        # alt satır: tempo · nabız · süre
        pace = 1000 / v if v > 0.8 else None
        first = ("TIRMANIŞ", f"{interp(self.t, self.gain, at):.0f} m") if self.patika else ("TEMPO", (mmss(pace) + "/km") if pace and pace < 900 else "–")
        cols = [first,
                ("NABIZ", f"{hr:.0f}" if hr else "–"), ("SÜRE", mmss(at, hours=True))]
        x = 60
        for lab, val in cols:
            d.text((x, 1395), lab, font=f("IBMPlexMono-Medium.ttf", 24), fill=(255, 255, 255, 170))
            d.text((x, 1418), val, font=f("Anton-Regular.ttf", 52), fill=WH + (255,))
            if lab == "NABIZ" and hr:
                r = 9 + 3 * abs(math.sin(at * hr / 60 * math.pi))   # nabız ritminde atan nokta
                tx = x + d.textlength(val, font=f("Anton-Regular.ttf", 52)) + 22
                d.ellipse((tx - r, 1452 - r, tx + r, 1452 + r), fill=(235, 64, 64, 255))
            x += 230 if lab != "SÜRE" else 0
        if alpha < 1:
            im.putalpha(im.getchannel("A").point(lambda p: int(p * alpha)))
        return im

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("veri"); ap.add_argument("giris"); ap.add_argument("cikis")
    ap.add_argument("--bitis", type=float, default=None); ap.add_argument("--baslik", default="")
    ap.add_argument("--maxrate", default="7M", help="en yüksek video bit hızı (ör. 4M); uzun videolarda dosyayı küçültür")
    ap.add_argument("--patika", action="store_true", help="tempo yerine tırmanış ve yükselti profili")
    ap.add_argument("--tirmanis", type=float, default=None, help="Strava'daki toplam tırmanış (m), sayaç bununla biter")
    ap.add_argument("--onizleme", default=None, help="yalnızca bu ilerlemede (0..1) tek kare PNG yaz")
    a = ap.parse_args()
    d = json.load(open(a.veri, encoding="utf-8")); K = Katman(d, a.baslik, a.patika, a.tirmanis)
    if a.onizleme is not None:
        K.frame(float(a.onizleme)).save(a.cikis); return
    dur = float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", a.giris]).decode())
    end = min(a.bitis or dur, dur); n = int(dur * FPS); fade = int(0.6 * FPS)
    ff = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-i", a.giris, "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
                           "-filter_complex", f"[0:v]scale={W}:{H},fps={FPS}[b];[b][1:v]overlay=0:0:shortest=1[v]", "-map", "[v]", "-map", "0:a?",
                           "-c:v", "libx264", "-preset", "medium", "-crf", "21", "-maxrate", a.maxrate, "-bufsize", str(int(a.maxrate.rstrip("M")) * 2) + "M", "-pix_fmt", "yuv420p",
                           "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", a.cikis], stdin=subprocess.PIPE)
    blank = Image.new("RGBA", (W, H), (0, 0, 0, 0)).tobytes(); ne = int(end * FPS)
    for i in range(n):
        if i >= ne: ff.stdin.write(blank); continue
        u = min(1.0, i / max(1, ne - fade - 1))          # son 0,6 sn'de toplam değerde dur ve sön
        al = 1.0 if i < ne - fade else max(0.0, (ne - i) / fade)
        al = min(al, i / 9) if i < 9 else al              # açılışta 0,3 sn belirme
        ff.stdin.write(K.frame(u, al).tobytes())
        if i % 150 == 0: print(f"{i}/{n}", flush=True)
    ff.stdin.close(); ff.wait()
    if ff.returncode: sys.exit("ffmpeg hata verdi")

if __name__ == "__main__":
    main()
