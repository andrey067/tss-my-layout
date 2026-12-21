#!/usr/bin/env python3
"""System resources screen: data collection and rendering (480x320 canvas).

Rendered at 2x and downsampled so arcs, charts and text are anti-aliased.
"""

import json
import math
import os
import socket
import subprocess
import time
from collections import deque
from datetime import datetime

from PIL import Image, ImageDraw, ImageFont

from shared import W, H

# ── Supersampling ──────────────────────────────────────────────
S = 2

# ── Palette (graphite + accents) ───────────────────────────────
BG = (9, 11, 15)
PANEL = (19, 23, 30)
EDGE = (33, 39, 50)
TRACK = (38, 44, 56)
TEXT = (232, 237, 243)
MUTED = (128, 137, 150)
FAINT = (72, 80, 94)

TEAL = (45, 212, 191)
VIOLET = (167, 139, 250)
BLUE = (96, 165, 250)
PINK = (244, 114, 182)
AMBER = (251, 191, 36)
ROSE = (251, 113, 133)

# ── Fonts ──────────────────────────────────────────────────────
_REGULAR = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/Library/Fonts/Arial.ttf",
]
_BOLD = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/Library/Fonts/Arial Bold.ttf",
]
_font_cache = {}


def font(size, bold=False):
    key = (size, bold)
    if key not in _font_cache:
        loaded = None
        for path in _BOLD if bold else _REGULAR:
            try:
                loaded = ImageFont.truetype(path, size * S)
                break
            except OSError:
                continue
        _font_cache[key] = loaded or ImageFont.load_default()
    return _font_cache[key]


# ── Config ─────────────────────────────────────────────────────
_SKIP_IFACE = ("lo", "docker", "br-", "veth", "cni", "flannel", "tailscale", "virbr", "kube", "vxlan")
HISTORY = 90


def _mounts_of(node):
    found = []
    for mp in node.get("mountpoints") or [node.get("mountpoint")]:
        if mp and not mp.startswith(("/boot", "[SWAP]", "/snap")):
            found.append(mp)
    for child in node.get("children") or []:
        found.extend(_mounts_of(child))
    return found


def list_disks(psutil):
    """Physical disks as (name, pct|None, total_bytes); pct None = not mounted."""
    try:
        out = subprocess.run(
            ["lsblk", "-J", "-b", "-o", "NAME,SIZE,TYPE,MOUNTPOINT"],
            capture_output=True, text=True, timeout=3, check=True,
        ).stdout
        devices = json.loads(out).get("blockdevices", [])
    except Exception:
        devices = []

    disks = []
    for dev in devices:
        if dev.get("type") != "disk" or dev["name"].startswith(("loop", "zram", "sr")):
            continue
        mounts = _mounts_of(dev)
        if not mounts:
            disks.append((dev["name"], None, int(dev.get("size") or 0)))
            continue
        mount = "/" if "/" in mounts else mounts[0]
        try:
            u = psutil.disk_usage(mount)
        except OSError:
            continue
        name = "root" if mount == "/" else os.path.basename(mount.rstrip("/")) or dev["name"]
        disks.append((name, u.percent, u.total))

    if not disks:  # fallback (no lsblk, e.g. macOS)
        try:
            u = psutil.disk_usage("/")
            disks.append(("root", u.percent, u.total))
        except OSError:
            pass
    return disks


def _host_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return ""


# ── Data collection ────────────────────────────────────────────
def _net_totals(psutil):
    wanted = os.getenv("NET_IFACE", "").strip()
    sent = recv = 0
    for name, c in psutil.net_io_counters(pernic=True).items():
        if wanted:
            if name != wanted:
                continue
        elif name.startswith(_SKIP_IFACE):
            continue
        sent += c.bytes_sent
        recv += c.bytes_recv
    return sent, recv


def _cpu_temp(psutil):
    try:
        temps = psutil.sensors_temperatures()
    except Exception:
        return 0.0
    for name in ("k10temp", "coretemp", "cpu_thermal", "zenpower", "soc_dts0"):
        if temps.get(name):
            for entry in temps[name]:
                if entry.label in ("Tctl", "Tdie", "Package id 0"):
                    return entry.current
            return temps[name][0].current
    for entries in temps.values():
        if entries:
            return entries[0].current
    return 0.0


def get_local_stats():
    try:
        import psutil
    except ImportError:
        return {}

    mem = psutil.virtual_memory()
    disks = list_disks(psutil)
    sent, recv = _net_totals(psutil)
    try:
        load = os.getloadavg()
    except OSError:
        load = (0.0, 0.0, 0.0)

    return {
        "cpu": psutil.cpu_percent(interval=0),
        "cores": psutil.cpu_count() or 1,
        "load": load,
        "mem_pct": mem.percent,
        "mem_used": mem.total - mem.available,
        "mem_total": mem.total,
        "temp": _cpu_temp(psutil),
        "disks": disks,
        "net_sent": sent,
        "net_recv": recv,
        "uptime": time.time() - psutil.boot_time(),
    }


class SystemResourceScreen:
    def __init__(self):
        self.cpu_hist = deque(maxlen=HISTORY)
        self.rx_hist = deque(maxlen=HISTORY)
        self.tx_hist = deque(maxlen=HISTORY)
        self._prev = None
        self.hostname = socket.gethostname().split(".")[0]
        self.ip = _host_ip()

    def render(self):
        stats = get_local_stats()
        now = time.time()
        sent, recv = stats.get("net_sent", 0), stats.get("net_recv", 0)
        if self._prev:
            dt = now - self._prev[0]
            if dt > 0:
                self.tx_hist.append(max(0.0, (sent - self._prev[1]) / dt))
                self.rx_hist.append(max(0.0, (recv - self._prev[2]) / dt))
        self._prev = (now, sent, recv)
        self.cpu_hist.append(float(stats.get("cpu", 0)))

        stats["hostname"] = self.hostname
        stats["ip"] = self.ip
        stats["cpu_hist"] = list(self.cpu_hist)
        stats["rx_hist"] = list(self.rx_hist)
        stats["tx_hist"] = list(self.tx_hist)
        return render_resources_frame(stats)


# ── Formatting ─────────────────────────────────────────────────
def fmt_rate(bps):
    for unit, div in (("GB/s", 1e9), ("MB/s", 1e6), ("KB/s", 1e3)):
        if bps >= div:
            return f"{bps / div:.1f} {unit}"
    return f"{bps:.0f} B/s"


def fmt_size(b):
    for unit, div in (("T", 1e12), ("G", 1e9), ("M", 1e6)):
        if b >= div:
            return f"{b / div:.1f}{unit}" if b / div < 100 else f"{b / div:.0f}{unit}"
    return f"{b:.0f}B"


def fmt_uptime(seconds):
    s = int(seconds)
    d, h, m = s // 86400, (s % 86400) // 3600, (s % 3600) // 60
    return f"{d}d {h}h" if d else f"{h}h {m:02d}m"


_WEEKDAYS = ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"]
_MONTHS = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"]


def level_color(pct, base, warn=75, crit=90):
    if pct >= crit:
        return ROSE
    if pct >= warn:
        return AMBER
    return base


def mix(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


# ── Drawing primitives (all coords in 1x units) ────────────────
class Canvas:
    def __init__(self):
        self.img = Image.new("RGB", (W * S, H * S), BG)
        self.d = ImageDraw.Draw(self.img)

    @staticmethod
    def _s(v):
        return int(round(v * S))

    def panel(self, x0, y0, x1, y1, radius=10):
        self.d.rounded_rectangle(
            [self._s(x0), self._s(y0), self._s(x1), self._s(y1)],
            radius=self._s(radius), fill=PANEL, outline=EDGE, width=S,
        )

    def rect(self, x0, y0, x1, y1, fill, radius=0):
        if x1 <= x0:
            return
        box = [self._s(x0), self._s(y0), self._s(x1), self._s(y1)]
        if radius:
            r = min(self._s(radius), (box[3] - box[1]) // 2, (box[2] - box[0]) // 2)
            self.d.rounded_rectangle(box, radius=r, fill=fill)
        else:
            self.d.rectangle(box, fill=fill)

    def text(self, xy, s, size, color, bold=False, anchor="la"):
        self.d.text((self._s(xy[0]), self._s(xy[1])), s, font=font(size, bold), fill=color, anchor=anchor)

    def text_w(self, s, size, bold=False):
        return self.d.textlength(s, font=font(size, bold)) / S

    def circle(self, cx, cy, r, fill):
        self.d.ellipse([self._s(cx - r), self._s(cy - r), self._s(cx + r), self._s(cy + r)], fill=fill)

    def gauge(self, cx, cy, r, width, pct, color):
        box = [self._s(cx - r), self._s(cy - r), self._s(cx + r), self._s(cy + r)]
        start, sweep = 135, 270
        self.d.arc(box, start, start + sweep, fill=TRACK, width=self._s(width))
        pct = max(0.0, min(100.0, pct))
        if pct > 0.5:
            end = start + sweep * pct / 100
            self.d.arc(box, start, end, fill=color, width=self._s(width))
            # rounded caps
            rc = r - width / 2
            for ang in (start, end):
                a = math.radians(ang)
                self.circle(cx + rc * math.cos(a), cy + rc * math.sin(a), width / 2, color)

    def area_chart(self, x0, y0, x1, y1, data, color, vmax=None, fill=True):
        if len(data) < 2:
            return
        top = vmax if vmax is not None else max(max(data), 1e-9)
        n = HISTORY
        step = (x1 - x0) / (n - 1)
        offset = n - len(data)
        pts = []
        for i, v in enumerate(data):
            x = x0 + (offset + i) * step
            y = y1 - (min(v, top) / top) * (y1 - y0)
            pts.append((self._s(x), self._s(y)))
        if fill:
            poly = pts + [(pts[-1][0], self._s(y1)), (pts[0][0], self._s(y1))]
            self.d.polygon(poly, fill=mix(PANEL, color, 0.22))
        self.d.line(pts, fill=color, width=self._s(1.5), joint="curve")

    def done(self):
        return self.img.resize((W, H), Image.LANCZOS)


# ── Frame ──────────────────────────────────────────────────────
def get_version():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "VERSION")
    try:
        with open(path, "r", encoding="utf-8") as handle:
            version = handle.read().strip()
        return f"v{version}" if version else ""
    except OSError:
        return ""


def _gauge_card(c, x0, label, pct, value, sub, color):
    x1 = x0 + 150
    c.panel(x0, 42, x1, 176)
    cx, cy = (x0 + x1) / 2, 112
    c.text((x0 + 12, 52), label, 10, MUTED, bold=True)
    c.gauge(cx, cy, 40, 8, pct, color)
    c.text((cx, cy), value, 20, TEXT, bold=True, anchor="mm")
    c.text((cx, cy + 50), sub, 10, MUTED, anchor="mm")


def render_resources_frame(stats):
    c = Canvas()
    now = datetime.now()

    # ── Header ──
    c.circle(16, 20, 4, TEAL)
    c.text((26, 20), stats.get("hostname", "homelab").upper(), 15, TEXT, bold=True, anchor="lm")
    hx = 26 + c.text_w(stats.get("hostname", "homelab").upper(), 15, bold=True) + 10
    c.text((hx, 21), f"{stats.get('ip', '')}  ·  up {fmt_uptime(stats.get('uptime', 0))}", 10, MUTED, anchor="lm")
    c.text((472, 20), now.strftime("%H:%M"), 20, TEXT, bold=True, anchor="rm")
    tw = c.text_w(now.strftime("%H:%M"), 20, bold=True)
    date = f"{_WEEKDAYS[now.weekday()]} {now.day} {_MONTHS[now.month - 1]}"
    c.text((472 - tw - 8, 21), date, 10, MUTED, anchor="rm")

    # ── Gauges ──
    cpu = float(stats.get("cpu", 0))
    load = stats.get("load", (0, 0, 0))
    _gauge_card(c, 8, "CPU", cpu, f"{cpu:.0f}%",
                f"load {load[0]:.2f} · {stats.get('cores', 0)} cores", level_color(cpu, TEAL))

    mem = float(stats.get("mem_pct", 0))
    _gauge_card(c, 165, "MEMÓRIA", mem, f"{mem:.0f}%",
                f"{fmt_size(stats.get('mem_used', 0))} / {fmt_size(stats.get('mem_total', 0))}",
                level_color(mem, VIOLET))

    temp = float(stats.get("temp", 0))
    tcolor = ROSE if temp >= 80 else AMBER if temp >= 65 else BLUE
    tstate = "crítico" if temp >= 80 else "quente" if temp >= 65 else "normal"
    _gauge_card(c, 322, "TEMPERATURA", temp, f"{temp:.0f}°", tstate, tcolor)

    # ── CPU history ──
    c.panel(8, 182, 236, 312)
    c.text((20, 192), "CPU · HISTÓRICO", 10, MUTED, bold=True)
    hist = stats.get("cpu_hist", [])
    avg = sum(hist) / len(hist) if hist else 0
    c.text((224, 192), f"média {avg:.0f}%", 10, MUTED, anchor="ra")
    gx0, gy0, gx1, gy1 = 20, 212, 224, 300
    for frac in (0.0, 0.5, 1.0):
        y = gy1 - (gy1 - gy0) * frac
        c.rect(gx0, y, gx1, y + 0.5, EDGE)
    c.area_chart(gx0, gy0, gx1, gy1, hist, level_color(cpu, TEAL), vmax=100)

    # ── Network ──
    c.panel(244, 182, 472, 232)
    rx = stats.get("rx_hist", [])
    tx = stats.get("tx_hist", [])
    c.text((256, 191), "REDE", 10, MUTED, bold=True)
    c.text((300, 190), f"↓ {fmt_rate(rx[-1] if rx else 0)}", 11, BLUE, bold=True)
    c.text((460, 190), f"↑ {fmt_rate(tx[-1] if tx else 0)}", 11, PINK, bold=True, anchor="ra")
    peak = max(rx + tx + [1.0])
    c.area_chart(256, 206, 460, 226, rx, BLUE, vmax=peak)
    c.area_chart(256, 206, 460, 226, tx, PINK, vmax=peak, fill=False)

    # ── Disks ──
    disks = stats.get("disks", [])[:4]
    c.panel(244, 238, 472, 312)
    c.text((256, 247), "DISCOS", 10, MUTED, bold=True)
    gap = 14 if len(disks) > 3 else 17
    for i, (name, pct, total) in enumerate(disks):
        y = 268 + i * gap
        c.text((256, y), name, 10, TEXT, anchor="lm")
        if pct is None:
            c.text((306, y), "não montado", 10, FAINT, anchor="lm")
            c.text((460, y), fmt_size(total), 10, FAINT, anchor="rm")
            continue
        c.rect(306, y - 3, 384, y + 3, TRACK, radius=3)
        c.rect(306, y - 3, 306 + 78 * min(pct, 100) / 100, y + 3, level_color(pct, TEAL), radius=3)
        c.text((460, y), f"{pct:.0f}% · {fmt_size(total)}", 10, MUTED, anchor="rm")
    if not disks:
        c.text((256, 270), "sem dados", 10, FAINT, anchor="lm")

    return c.done()
