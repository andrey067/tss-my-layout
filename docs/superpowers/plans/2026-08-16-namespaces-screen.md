# Namespaces Screen Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the CLUSTER (deployments) screen with a NAMESPACES screen that rotates through cluster namespaces one at a time, each showing a radial health gauge, bold text, thin mono bars, restarts and a CPU sparkline — styles borrowed from `mathoudebine/turing-smart-screen-python`.

**Architecture:** Rework `cluster_screen.py` into a namespaces-oriented module: new `parse_namespaces` + `parse_pods_by_namespace` parsers, a `NamespaceInfo` dataclass, `aggregate_namespaces()` and `collect_namespaces()` (4 kubectl calls, `rs.json` removed), a `NamespaceScreen` class with rotation + CPU sparkline history, and new render functions (`render_namespace_frame`, `render_namespace_offline`, `draw_radial_gauge`). `screen.py` switches to `NamespaceScreen` and updated env vars with fallback.

**Tech Stack:** Python 3.8+, stdlib (`subprocess`, `json`, `time`, `datetime`, `dataclasses`, `collections.deque`), Pillow, existing `shared.py` helpers. No new dependencies.

## Global Constraints

- Python 3.8+ compatible (no match statements, no `str.removeprefix`).
- Line length ≤ 100; ruff `select = ["E4", "E7", "E9", "F"]`, ignore `E701`.
- Never call `kubectl` at import time — only inside `collect_namespaces()`.
- All `kubectl` calls must have a `timeout=`.
- Tests run via `.venv/bin/python -m unittest tests/smoke_test.py -v` (unittest, no pytest/mocks).
- No new requirements in `requirements.txt`.
- Reuse `shared.py` helpers (`new_frame`, `draw_bar`, `draw_sparkline`, `draw_corners`, `truncate`, `usage_color`, fonts, palette).
- Env vars: new `NAMESPACES_SCREEN_SECONDS=40`, `NS_ROTATE_SECONDS=5`; fallback reads `CLUSTER_SCREEN_SECONDS` / `DEPLOY_ROTATE_SECONDS` when new vars unset. `RESOURCES_SCREEN_SECONDS` unchanged.
- Namespace filter: exclude `kube-node-lease`, `kube-public`. Keep `kube-system`, `default` and all others from `kubectl get ns`.
- Remove `rs.json` query and the `parse_pods`/`merge`/`ClusterDeployment`/`deployment_status`/`_uptime_seconds`/`render_cluster_frame`/`render_cluster_offline`/`collect_cluster`/`ClusterScreen` cluster-era code.

---

### Task 1: Namespace parsers (`parse_namespaces`, `parse_pods_by_namespace`)

**Files:**
- Modify: `cluster_screen.py`
- Test: `tests/smoke_test.py`

**Interfaces:**
- Consumes: nothing new (existing `parse_cpu`, `parse_mem` stay).
- Produces (used by Tasks 2–5):
  - `parse_namespaces(ns_json: str) -> list[str]` — sorted names, excluding `kube-node-lease` and `kube-public`.
  - `parse_pods_by_namespace(pods_json: str) -> dict[str, tuple[str, int, str, str]]` — pod_name → `(namespace, restarts, error_reason, created_ts)`.

- [ ] **Step 1: Write the failing tests** — append to `tests/smoke_test.py`:

```python
NS_JSON = """{
  "items": [
    {"metadata": {"name": "argocd"}, "status": {"phase": "Active"}},
    {"metadata": {"name": "kube-node-lease"}, "status": {"phase": "Active"}},
    {"metadata": {"name": "default"}, "status": {"phase": "Active"}},
    {"metadata": {"name": "kube-public"}, "status": {"phase": "Active"}}
  ]
}"""

PODS_NS_JSON = """{
  "items": [
    {"metadata": {"name": "pod-1", "namespace": "argocd", "creationTimestamp": "2026-08-16T10:00:00Z"},
     "status": {"containerStatuses": [
       {"restartCount": 3, "state": {"running": {}}}]}},
    {"metadata": {"name": "pod-2", "namespace": "argocd", "creationTimestamp": "2026-08-16T11:00:00Z"},
     "status": {"containerStatuses": [
       {"restartCount": 1, "state": {"waiting": {"reason": "ImagePullBackOff"}}}]}},
    {"metadata": {"name": "pod-3", "namespace": "default", "creationTimestamp": "2026-08-15T09:00:00Z"},
     "status": {"containerStatuses": [{"restartCount": 0, "state": {"running": {}}}]}}
  ]
}"""


class NamespaceParsingTests(unittest.TestCase):
    def test_parse_namespaces_filters_and_sorts(self):
        names = parse_namespaces(NS_JSON)
        self.assertEqual(names, ["argocd", "default"])

    def test_parse_pods_by_namespace(self):
        pods = parse_pods_by_namespace(PODS_NS_JSON)
        self.assertEqual(pods["pod-1"][0], "argocd")
        self.assertEqual(pods["pod-1"][1], 3)
        self.assertEqual(pods["pod-1"][2], "")
        self.assertEqual(pods["pod-2"][2], "ImagePullBackOff")
        self.assertEqual(pods["pod-3"][0], "default")
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m unittest tests.smoke_test.py -v`
Expected: FAIL with `ImportError: cannot import name 'parse_namespaces'`. Note: the existing test file imports will fail on the new names too — the test discovery may error before running; that is acceptable. If the import error hides all tests, verify with `python -c "import cluster_screen"` raises `AttributeError`-free (module imports OK) and the names are undefined.

- [ ] **Step 3: Implement parsers** — append to `cluster_screen.py`:

```python
EXCLUDED_NAMESPACES = {"kube-node-lease", "kube-public"}


def parse_namespaces(ns_json):
    data = json.loads(ns_json)
    names = [
        item["metadata"]["name"]
        for item in data.get("items", [])
        if item.get("metadata", {}).get("name") not in EXCLUDED_NAMESPACES
    ]
    names.sort()
    return names


def parse_pods_by_namespace(pods_json):
    result = {}
    for pod in json.loads(pods_json).get("items", []):
        meta = pod.get("metadata", {})
        pod_name = meta.get("name")
        if not pod_name or not meta.get("namespace"):
            continue
        restarts = 0
        reason = ""
        for cstatus in pod.get("status", {}).get("containerStatuses", []):
            restarts += int(cstatus.get("restartCount", 0) or 0)
            if not reason:
                waiting = cstatus.get("state", {}).get("waiting", {})
                reason = waiting.get("reason", "")
        result[pod_name] = (meta["namespace"], restarts, reason, meta.get("creationTimestamp", ""))
    return result
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m unittest tests.smoke_test.py -v`
Expected: `NamespaceParsingTests` PASS, existing tests PASS.

- [ ] **Step 5: Commit**

```bash
git add cluster_screen.py tests/smoke_test.py
git commit -m "feat(namespaces): add namespace and pod-by-namespace parsers"
```

---

### Task 2: `NamespaceInfo` model + `aggregate_namespaces`

**Files:**
- Modify: `cluster_screen.py`
- Test: `tests/smoke_test.py`

**Interfaces:**
- Consumes: `parse_deployments`, `parse_pods_by_namespace`, `parse_top_pods`, `parse_namespaces` from Task 1.
- Produces (used by Tasks 3–5):
  - `@dataclass NamespaceInfo` with fields: `name, total_deploys, healthy_deploys, ready_pods, total_pods, restarts, cpu_m, mem_mi, node_cpu_m, node_mem_mi, error_reason`.
  - `health_pct` property → `float | None` (`None` when `total_deploys == 0`).
  - `aggregate_namespaces(namespaces, deployments, pods, top, node_cpu_m, node_mem_mi) -> list[NamespaceInfo]`.

- [ ] **Step 1: Write the failing tests** — append to `tests/smoke_test.py`:

```python
from cluster_screen import NamespaceInfo, aggregate_namespaces
from cluster_screen import (
    parse_deployments,
    parse_namespaces,
    parse_pods_by_namespace,
    parse_top_pods,
    parse_node_allocatable,
)

AGG_NS = ["argocd", "default"]
AGG_DEPS = parse_deployments("""{
  "items": [
    {"metadata": {"name": "a-app", "namespace": "argocd"},
     "spec": {"replicas": 1},
     "status": {"readyReplicas": 1, "availableReplicas": 1,
       "conditions": [{"type": "Available", "status": "True", "reason": "MinimumReplicasAvailable"}]}},
    {"metadata": {"name": "b-app", "namespace": "argocd"},
     "spec": {"replicas": 2},
     "status": {"readyReplicas": 0, "availableReplicas": 0,
       "conditions": [{"type": "Available", "status": "False", "reason": "MinimumReplicasUnavailable"}]}},
    {"metadata": {"name": "c-app", "namespace": "default"},
     "spec": {"replicas": 1},
     "status": {"readyReplicas": 1, "availableReplicas": 1,
       "conditions": [{"type": "Available", "status": "True", "reason": "MinimumReplicasAvailable"}]}}
  ]
}""")
AGG_PODS = {
    "pod-1": ("argocd", 3, "", "2026-08-16T10:00:00Z"),
    "pod-2": ("argocd", 1, "ImagePullBackOff", "2026-08-16T11:00:00Z"),
    "pod-3": ("default", 0, "", "2026-08-15T09:00:00Z"),
}
AGG_TOP = {"pod-1": (40, 500), "pod-2": (2, 12), "pod-3": (5, 60)}


class NamespaceAggregateTests(unittest.TestCase):
    def test_aggregate_namespaces(self):
        rows = aggregate_namespaces(AGG_NS, AGG_DEPS, AGG_PODS, AGG_TOP, 4000, 15402)
        a = [r for r in rows if r.name == "argocd"][0]
        d = [r for r in rows if r.name == "default"][0]
        self.assertEqual(a.total_deploys, 2)
        self.assertEqual(a.healthy_deploys, 1)
        self.assertEqual(a.health_pct, 50.0)
        self.assertEqual(a.restarts, 4)
        self.assertEqual(a.cpu_m, 42)
        self.assertEqual(a.mem_mi, 512)
        self.assertEqual(a.ready_pods, 1)
        self.assertEqual(a.total_pods, 2)
        self.assertEqual(a.error_reason, "ImagePullBackOff")
        self.assertEqual(d.health_pct, 100.0)
        self.assertEqual(d.total_pods, 1)
        self.assertEqual(d.ready_pods, 1)

    def test_health_pct_none_when_no_deploys(self):
        rows = aggregate_namespaces(["empty"], [], {}, {}, 4000, 15402)
        self.assertEqual(rows[0].total_deploys, 0)
        self.assertIsNone(rows[0].health_pct)
```

Note: `ready_pods` is derived from pod readiness (all pods considered ready unless the 1st container is waiting). For the tests above, define readiness as: a pod counts as ready when it has no waiting-reason container and at least one `containerStatuses` entry. The `b-app` degraded deployment is accounted via `healthy_deploys`; `ready_pods` counts pods, not deployments.

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m unittest tests.smoke_test.py -v`
Expected: FAIL with `ImportError: cannot import name 'NamespaceInfo'`

- [ ] **Step 3: Implement model and aggregation** — append to `cluster_screen.py`:

```python
@dataclass
class NamespaceInfo:
    name: str
    total_deploys: int = 0
    healthy_deploys: int = 0
    ready_pods: int = 0
    total_pods: int = 0
    restarts: int = 0
    cpu_m: int = 0
    mem_mi: int = 0
    node_cpu_m: int = 0
    node_mem_mi: int = 0
    error_reason: str = ""

    @property
    def health_pct(self):
        if self.total_deploys == 0:
            return None
        return self.healthy_deploys / self.total_deploys * 100


def _pod_is_ready(pod_entry):
    # pod_entry = (namespace, restarts, reason, created)
    return not pod_entry[2]


def aggregate_namespaces(namespaces, deployments, pods, top, node_cpu_m, node_mem_mi):
    ns_pods = {}
    for pod_name, (namespace, restarts, reason, _created) in pods.items():
        entry = ns_pods.setdefault(namespace, {"restarts": 0, "ready": 0, "total": 0, "reason": "", "cpu_m": 0, "mem_mi": 0})
        entry["restarts"] += restarts
        entry["total"] += 1
        if _pod_is_ready((namespace, restarts, reason, _created)):
            entry["ready"] += 1
        if reason and not entry["reason"]:
            entry["reason"] = reason
    for pod_name, (cpu_m, mem_mi) in top.items():
        pod_info = pods.get(pod_name)
        if pod_info:
            ns_pods[pod_info[0]]["cpu_m"] += cpu_m
            ns_pods[pod_info[0]]["mem_mi"] += mem_mi

    ns_deploys = {}
    for d in deployments:
        entry = ns_deploys.setdefault(d["namespace"], {"total": 0, "healthy": 0})
        entry["total"] += 1
        conditions = d["conditions"]
        avail = conditions.get("Available", {})
        prog = conditions.get("Progressing", {})
        degraded = (
            (d["replicas"] > 0 and d["available"] < d["replicas"])
            or avail.get("status") == "False"
            or prog.get("status") == "False"
        )
        if not degraded:
            entry["healthy"] += 1

    out = []
    for ns in namespaces:
        p = ns_pods.get(ns, {"restarts": 0, "ready": 0, "total": 0, "reason": "", "cpu_m": 0, "mem_mi": 0})
        dp = ns_deploys.get(ns, {"total": 0, "healthy": 0})
        out.append(NamespaceInfo(
            name=ns,
            total_deploys=dp["total"],
            healthy_deploys=dp["healthy"],
            ready_pods=p["ready"],
            total_pods=p["total"],
            restarts=p["restarts"],
            cpu_m=p["cpu_m"],
            mem_mi=p["mem_mi"],
            node_cpu_m=node_cpu_m,
            node_mem_mi=node_mem_mi,
            error_reason=p["reason"],
        ))
    return out
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m unittest tests.smoke_test.py -v`
Expected: `NamespaceAggregateTests` PASS, previous tests PASS.

- [ ] **Step 5: Commit**

```bash
git add cluster_screen.py tests/smoke_test.py
git commit -m "feat(namespaces): NamespaceInfo model and aggregation"
```

---

### Task 3: Radial gauge + render functions

**Files:**
- Modify: `cluster_screen.py`
- Test: `tests/smoke_test.py`

**Interfaces:**
- Consumes: `NamespaceInfo`, `health_pct`, `_cpu_pct`, `_mem_pct` from Task 2.
- Produces (used by Task 4):
  - `draw_radial_gauge(draw, cx, cy, radius, bar_width, pct, color, text) -> None`
  - `render_namespace_frame(info: NamespaceInfo, idx: int, total: int, version: str, sparkline: list[float] | None = None) -> Image.Image`
  - `render_namespace_offline(reason: str, version: str) -> Image.Image`
  - `namespace_status(info: NamespaceInfo) -> tuple[str, tuple]` → `("OK", GREEN)` / `("DEGRADED", RED)` / `("INFO", WHITE_DIM)`.

Note: `_cpu_pct` and `_mem_pct` already exist in the module and are kept.

- [ ] **Step 1: Write the failing tests** — append to `tests/smoke_test.py`:

```python
from cluster_screen import (
    NamespaceInfo,
    draw_radial_gauge,
    namespace_status,
    render_namespace_frame,
    render_namespace_offline,
)


class NamespaceRenderTests(unittest.TestCase):
    def test_render_namespace_frame_size(self):
        info = NamespaceInfo(name="argocd", total_deploys=2, healthy_deploys=2,
                             ready_pods=2, total_pods=2, restarts=4, cpu_m=42,
                             mem_mi=512, node_cpu_m=4000, node_mem_mi=15402)
        img = render_namespace_frame(info, 1, 14, "v1.2.0")
        self.assertEqual(img.size, (W, H))

    def test_render_with_sparkline(self):
        info = NamespaceInfo(name="argocd", total_deploys=1, healthy_deploys=1,
                             cpu_m=42, mem_mi=512, node_cpu_m=4000, node_mem_mi=15402)
        img = render_namespace_frame(info, 1, 14, "v1.2.0", sparkline=[1.0, 2.0, 3.0])
        self.assertEqual(img.size, (W, H))

    def test_render_degraded_with_reason(self):
        info = NamespaceInfo(name="argocd", total_deploys=2, healthy_deploys=1,
                             cpu_m=42, mem_mi=512, node_cpu_m=4000, node_mem_mi=15402,
                             error_reason="ImagePullBackOff")
        img = render_namespace_frame(info, 2, 14, "v1.2.0")
        self.assertEqual(img.size, (W, H))

    def test_render_offline(self):
        img = render_namespace_offline("deploy: unable to connect", "v1.2.0")
        self.assertEqual(img.size, (W, H))

    def test_namespace_status(self):
        self.assertEqual(namespace_status(NamespaceInfo(name="a", total_deploys=1, healthy_deploys=1))[0], "OK")
        self.assertEqual(namespace_status(NamespaceInfo(name="a", total_deploys=2, healthy_deploys=1))[0], "DEGRADED")
        self.assertEqual(namespace_status(NamespaceInfo(name="a"))[0], "INFO")

    def test_draw_radial_gauge(self):
        from shared import new_frame
        img = new_frame()
        draw = ImageDraw.Draw(img)
        draw_radial_gauge(draw, 90, 90, 60, 12, 50.0, GREEN, "50%")
        self.assertEqual(img.size, (W, H))
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m unittest tests.smoke_test.py -v`
Expected: FAIL with `ImportError: cannot import name 'draw_radial_gauge'`

- [ ] **Step 3: Implement render functions** — append to `cluster_screen.py`:

```python
def namespace_status(info):
    if info.total_deploys == 0:
        return "INFO", WHITE_DIM
    if info.healthy_deploys == info.total_deploys:
        return "OK", GREEN
    return "DEGRADED", RED


def draw_radial_gauge(draw, cx, cy, radius, bar_width, pct, color, text=None):
    """Segmented radial gauge: pct in 0..100 (None -> empty track)."""
    bbox = [cx - radius, cy - radius, cx + radius, cy + radius]
    # Background track (segmented)
    track_color = (40, 25, 70)
    for start in range(135, 405, 30):
        draw.arc(bbox, start, start + 22, fill=track_color, width=bar_width)
    if pct is None or pct <= 0:
        pass
    else:
        full_start = 135
        sweep = (pct / 100.0) * 270
        for start in range(135, 405, 30):
            seg_start = (start - full_start) / 270.0 * 100.0
            seg_end = seg_start + (30 / 270.0 * 100.0)
            if pct <= seg_start:
                break
            draw.arc(bbox, start, start + 22, fill=color, width=bar_width)
    if text:
        draw.text((cx, cy), text, fill=WHITE_DIM, font=FONT_DATA, anchor="mm")


def _header_ns(draw, version):
    draw.rectangle([8, 6, W - 9, 8], fill=PURPLE)
    draw.text((10, 10), "NAMESPACES", fill=PURPLE, font=FONT_BIG)
    draw.text((228, 14), version, fill=GREEN, font=FONT_TINY)
    draw.rectangle([8, 34, W - 9, 35], fill=PURPLE_DIM)


def _fmt_bar_label(label, value, pct, color):
    return label, value, pct, color


def render_namespace_frame(info, idx, total, version, sparkline=None):
    img = new_frame()
    draw = ImageDraw.Draw(img)
    _header_ns(draw, version)

    label, color = namespace_status(info)
    name = truncate(info.name, FONT_BIG, 200, draw)
    draw.text((18, 46), name, fill=color, font=FONT_BIG)
    draw.text((300, 50), f"[{label}]", fill=color, font=FONT_SMALL)
    draw.text((428, 50), f"{idx}/{total}", fill=WHITE_DIM, font=FONT_SMALL)

    # Radial gauge (left)
    gauge_color = GREEN
    if info.total_deploys > 0:
        hp = info.health_pct
        if hp is None:
            gauge_color = WHITE_DIM
        elif hp >= 100:
            gauge_color = GREEN
        elif hp <= 0:
            gauge_color = RED
        else:
            gauge_color = ORANGE
        text = "--" if hp is None else f"{hp:.0f}%"
    else:
        text = "--"
    draw_radial_gauge(draw, 70, 110, 46, 9, info.health_pct, gauge_color, text)
    draw.text((70, 172), "HEALTH", fill=GREEN_DIM, font=FONT_TINY, anchor="mm")

    # DEPLOYS + PODS (bold text right side)
    draw.text((140, 52), f"DEPLOYS {info.healthy_deploys}/{info.total_deploys}", fill=GREEN if label != "DEGRADED" else RED, font=FONT_DATA)
    draw.text((140, 78), f"PODS    {info.ready_pods}/{info.total_pods}", fill=CYAN, font=FONT_DATA)

    # Thin mono bars (GRAPH style)
    cpu_pct = _cpu_pct(info.cpu_m, info.node_cpu_m)
    mem_pct = _mem_pct(info.mem_mi, info.node_mem_mi)
    draw.text((140, 108), f"CPU {info.cpu_m}m", fill=CYAN, font=FONT_DATA)
    draw.text((232, 108), f"{cpu_pct:.0f}%", fill=usage_color(cpu_pct), font=FONT_DATA)
    draw_bar(draw, 275, 112, 180, 5, cpu_pct, usage_color(cpu_pct))

    draw.text((140, 134), f"MEM {info.mem_mi}Mi", fill=CYAN, font=FONT_DATA)
    draw.text((232, 134), f"{mem_pct:.0f}%", fill=usage_color(mem_pct), font=FONT_DATA)
    draw_bar(draw, 275, 138, 180, 5, mem_pct, usage_color(mem_pct))

    restarts = info.restarts
    restart_color = RED if restarts >= 5 else (ORANGE if restarts >= 1 else GREEN)
    draw.text((140, 160), f"REST {restarts}", fill=restart_color, font=FONT_DATA)
    draw_bar(draw, 275, 164, 180, 5, min(restarts, 10) / 10 * 100, restart_color)

    reason = info.error_reason
    if reason:
        draw.text((140, 184), f"\u26a0 {reason}", fill=RED, font=FONT_SMALL)

    # Sparkline (LINE_GRAPH style)
    if sparkline:
        draw_sparkline(draw, 8, 210, W - 17, 70, list(sparkline), CYAN)
    else:
        draw.rectangle([8, 210, W - 9, 280], outline=(40, 25, 70))

    draw_corners(draw)
    return img


def render_namespace_offline(reason, version):
    img = new_frame()
    draw = ImageDraw.Draw(img)
    _header_ns(draw, version)
    draw.text((18, 60), "NAMESPACES OFFLINE", fill=RED, font=FONT_BIG)
    if reason:
        draw.text((18, 100), truncate(reason, FONT_SMALL, W - 40, draw), fill=ORANGE, font=FONT_SMALL)
    draw_corners(draw)
    return img
```

Add `draw_sparkline` to the `shared` import list at the top of `cluster_screen.py`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m unittest tests.smoke_test.py -v`
Expected: `NamespaceRenderTests` PASS, previous tests PASS.

- [ ] **Step 5: Commit**

```bash
git add cluster_screen.py tests/smoke_test.py
git commit -m "feat(namespaces): radial gauge and namespace frame rendering"
```

---

### Task 4: `collect_namespaces` + `NamespaceScreen` rotation class

**Files:**
- Modify: `cluster_screen.py`
- Test: `tests/smoke_test.py`

**Interfaces:**
- Consumes: all parsers, `aggregate_namespaces`, `render_namespace_frame`, `render_namespace_offline`, `get_version` from Tasks 1–3.
- Produces (used by Task 5):
  - `collect_namespaces() -> tuple[list[NamespaceInfo], str]`
  - `class NamespaceScreen` with `reset()`, `finished() -> bool`, `render() -> Image.Image`.

- [ ] **Step 1: Write the failing tests** — append to `tests/smoke_test.py`:

```python
class NamespaceScreenTests(unittest.TestCase):
    def test_collect_failure_returns_empty_and_reason(self):
        real_run = subprocess.run

        def fake_run(cmd, **kwargs):
            raise FileNotFoundError("kubectl not found")

        cs.subprocess.run = fake_run
        try:
            deps, err = cs.collect_namespaces()
            self.assertEqual(deps, [])
            self.assertNotEqual(err, "")
        finally:
            cs.subprocess.run = real_run

    def test_rotation_advances_and_wraps(self):
        info = NamespaceInfo(name="a", total_deploys=1, healthy_deploys=1)
        screen = cs.NamespaceScreen()
        screen.namespaces = [info, info, info]
        screen._load_ts = time.time()
        screen._advance_ts = 0
        screen._rotate_seconds = 5
        t0 = 1000.0
        screen._advance(t0)
        self.assertEqual(screen.idx, 0)
        screen._advance(t0 + 5)
        self.assertEqual(screen.idx, 1)
        screen._advance(t0 + 10)
        self.assertEqual(screen.idx, 2)
        screen._advance(t0 + 15)
        self.assertEqual(screen.idx, 0)
        self.assertTrue(screen.finished())

    def test_empty_list_render_offline(self):
        screen = cs.NamespaceScreen()
        screen.namespaces = []
        screen.error = "ns: unable to connect"
        screen._load_ts = time.time()
        img = screen.render()
        self.assertEqual(img.size, (W, H))

    def test_sparkline_accumulates_cpu(self):
        screen = cs.NamespaceScreen()
        screen.namespaces = [NamespaceInfo(name="a", total_deploys=1, healthy_deploys=1, cpu_m=41)]
        screen._load_ts = time.time()
        screen._advance_ts = time.time()
        screen.render()
        screen.render()
        self.assertGreaterEqual(len(screen.cpu_hist), 1)
        self.assertLessEqual(len(screen.cpu_hist), 60)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m unittest tests.smoke_test.py -v`
Expected: FAIL with `AttributeError: module 'cluster_screen' has no attribute 'collect_namespaces'`

- [ ] **Step 3: Implement collector + rotation class** — append to `cluster_screen.py` (replacing the deleted cluster-era parts, keeping `_run_kubectl`):

```python
def collect_namespaces():
    ns_out, err = _run_kubectl(["get", "ns", "-o", "json"])
    if err:
        return [], f"ns: {err}"
    deps_out, err = _run_kubectl(["get", "deploy", "-A", "-o", "json"])
    if err:
        return [], f"deploy: {err}"
    pods_out, err = _run_kubectl(["get", "pods", "-A", "-o", "json"])
    if err:
        return [], f"pods: {err}"
    top_out, err = _run_kubectl(["top", "pods", "-A", "--no-headers"])
    if err:
        return [], f"top: {err}"
    node_cpu_m, node_mem_mi = 0, 0
    node_out, err = _run_kubectl(["get", "nodes", "-o", "json"])
    if not err and node_out:
        node_cpu_m, node_mem_mi = parse_node_allocatable(node_out)
    namespaces = parse_namespaces(ns_out)
    deployments = parse_deployments(deps_out)
    pods = parse_pods_by_namespace(pods_out)
    top = parse_top_pods(top_out)
    return aggregate_namespaces(namespaces, deployments, pods, top, node_cpu_m, node_mem_mi), ""


class NamespaceScreen:
    def __init__(self):
        self.namespaces = []
        self.error = ""
        self.idx = 0
        self._done = False
        self._load_ts = 0.0
        self._advance_ts = 0.0
        self.cpu_hist = deque(maxlen=60)
        # Env with fallback to legacy variable names
        self._rotate_seconds = max(1.0, float(os.getenv(
            "NS_ROTATE_SECONDS", os.getenv("DEPLOY_ROTATE_SECONDS", "5"))))
        self._scan_seconds = max(10.0, float(os.getenv(
            "NAMESPACES_SCREEN_SECONDS", os.getenv("CLUSTER_SCREEN_SECONDS", "40"))))
        self.version = get_version()

    def reset(self):
        self.namespaces = []
        self.error = ""
        self.idx = 0
        self._done = False
        self._load_ts = 0.0
        self._advance_ts = 0.0

    def finished(self):
        return self._done

    def _load(self):
        self.namespaces, self.error = collect_namespaces()
        self._load_ts = time.time()
        self.idx = 0
        self._advance_ts = 0.0
        self._done = not bool(self.namespaces)

    def _advance(self, now):
        if not self.namespaces:
            return
        if self._advance_ts == 0.0:
            self._advance_ts = now
            return
        if now - self._advance_ts < self._rotate_seconds:
            return
        self._advance_ts = now
        self.idx += 1
        if self.idx >= len(self.namespaces):
            self.idx = 0
            self._done = True

    def render(self):
        now = time.time()
        if not self.namespaces:
            if now - self._load_ts >= 5.0:
                self._load()
            return render_namespace_offline(self.error, self.version)
        if now - self._load_ts >= self._scan_seconds:
            self._load()
        self._advance(now)
        info = self.namespaces[self.idx]
        self.cpu_hist.append(float(info.cpu_m))
        return render_namespace_frame(info, self.idx + 1, len(self.namespaces), self.version, list(self.cpu_hist))
```

Add `from collections import deque` to the imports at the top of `cluster_screen.py`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m unittest tests.smoke_test.py -v`
Expected: `NamespaceScreenTests` PASS, previous tests PASS.

- [ ] **Step 5: Lint + Commit**

Run: `.venv/bin/ruff check cluster_screen.py tests/smoke_test.py`
Expected: no findings.

```bash
git add cluster_screen.py tests/smoke_test.py
git commit -m "feat(namespaces): namespace collector and rotation screen"
```

---

### Task 5: Remove cluster-era code from `cluster_screen.py`

**Files:**
- Modify: `cluster_screen.py`
- Test: `tests/smoke_test.py`

**Interfaces:**
- Consumes: nothing new.
- Produces: a clean `cluster_screen.py` containing only the namespace-era symbols.

- [ ] **Step 1: Write the failing test** — append to `tests/smoke_test.py`:

```python
class ClusterEraRemovalTests(unittest.TestCase):
    def test_cluster_era_symbols_removed(self):
        self.assertFalse(hasattr(cs, "parse_pods"))
        self.assertFalse(hasattr(cs, "ClusterDeployment"))
        self.assertFalse(hasattr(cs, "merge"))
        self.assertFalse(hasattr(cs, "deployment_status"))
        self.assertFalse(hasattr(cs, "render_cluster_frame"))
        self.assertFalse(hasattr(cs, "collect_cluster"))
        self.assertFalse(hasattr(cs, "ClusterScreen"))
```

- [ ] **Step 2: Run tests to verify it fails**

Run: `.venv/bin/python -m unittest tests.smoke_test.py -v`
Expected: FAIL — `ClusterEraRemovalTests` asserts False but symbols still exist.

- [ ] **Step 3: Remove cluster-era code**

Delete from `cluster_screen.py`:
- `BORDER`/`PURPLE_DIM` usage stays (used by `_header_ns`); keep needed imports.
- Remove `parse_pods` (rs-based), `ClusterDeployment` dataclass, `merge`, `deployment_status`, `_uptime_seconds`, `render_cluster_frame`, `render_cluster_offline`, `collect_cluster`, `ClusterScreen`.
- Remove now-unused imports and helpers: `fmt_uptime` (cluster-era), and any unused named import reported by ruff after deletion (the current file imports `CYAN, FONT_BIG, FONT_DATA, FONT_SMALL, FONT_TINY, GREEN, GREEN_DIM, ORANGE, PURPLE, PURPLE_DIM, RED, WHITE_DIM, W, draw_bar, draw_corners, new_frame, truncate, usage_color`; `draw_sparkline` is added in Task 3). Run `.venv/bin/ruff check cluster_screen.py` and remove whatever is flagged.

Also remove the legacy symbols from `tests/smoke_test.py`: `parse_pods`, `ClusterDeployment`, `merge`, `deployment_status`, `fmt_uptime`, `render_cluster_frame`, `render_cluster_offline` imports, and the test classes `ClusterParsingTests.test_parse_pods_maps_rs_to_deployment`, `ClusterMergeTests`, `ClusterRenderTests`, `ClusterScreenTests` (rotating deployments) — replace with the namespace-era tests already added in Tasks 1–4. Keep `MERGE_*`-class data only if referenced; otherwise remove.

- [ ] **Step 4: Run full suite + lint**

Run: `.venv/bin/python -m unittest tests/smoke_test.py -v`
Expected: all tests PASS (namespace-era only).

Run: `.venv/bin/ruff check .`
Expected: no findings.

- [ ] **Step 5: Commit**

```bash
git add cluster_screen.py tests/smoke_test.py
git commit -m "refactor(namespaces): remove cluster-era deployment code"
```

---

### Task 6: Integrate `NamespaceScreen` in `screen.py` + env vars

**Files:**
- Modify: `screen.py`
- Modify: `.env.example`
- Test: `tests/smoke_test.py`

**Interfaces:**
- Consumes: `NamespaceScreen` from Task 4.
- Produces: dashboard alternates Resources ⇄ NAMESPACES.

- [ ] **Step 1: Update imports in `screen.py`**

Replace `from cluster_screen import ClusterScreen` with `from cluster_screen import NamespaceScreen`, and `ClusterScreen()` with `NamespaceScreen()` in `run_dashboard()` (the rest of the rotation logic `phase`, `phase_start`, `cluster_screen.reset()` stays the same shape).

- [ ] **Step 2: Update env var reads in `screen.py`**

In `run_dashboard()`, change:

```python
    cluster_seconds = max(5.0, float(os.getenv("CLUSTER_SCREEN_SECONDS", "40")))
```

to:

```python
    cluster_seconds = max(5.0, float(os.getenv(
        "NAMESPACES_SCREEN_SECONDS", os.getenv("CLUSTER_SCREEN_SECONDS", "40"))))
```

- [ ] **Step 3: Write the failing test** — append to `tests/smoke_test.py`:

```python
from cluster_screen import NamespaceScreen

class NamespaceScreenIntegrationTests(unittest.TestCase):
    def test_namespace_screen_constructs(self):
        s = NamespaceScreen()
        self.assertIsInstance(s, NamespaceScreen)

    def test_env_vars_fallback(self):
        import os
        os.environ.pop("NS_ROTATE_SECONDS", None)
        os.environ["DEPLOY_ROTATE_SECONDS"] = "7"
        os.environ.pop("NAMESPACES_SCREEN_SECONDS", None)
        os.environ["CLUSTER_SCREEN_SECONDS"] = "30"
        s = NamespaceScreen()
        self.assertEqual(s._rotate_seconds, 7.0)
        self.assertEqual(s._scan_seconds, 30.0)
        os.environ.pop("DEPLOY_ROTATE_SECONDS", None)
        os.environ.pop("CLUSTER_SCREEN_SECONDS", None)
```

- [ ] **Step 4: Update `.env.example`** — replace the rotation block:

```bash
# Screen rotation (seconds)
RESOURCES_SCREEN_SECONDS=20
NAMESPACES_SCREEN_SECONDS=40
NS_ROTATE_SECONDS=5
```

- [ ] **Step 5: Run full suite + lint**

Run: `.venv/bin/python -m unittest tests/smoke_test.py -v`
Expected: all tests PASS.

Run: `.venv/bin/ruff check .`
Expected: no findings.

- [ ] **Step 6: Commit**

```bash
git add screen.py .env.example tests/smoke_test.py
git commit -m "feat(namespaces): alternate resources and namespace screens"
```

---

### Task 7: Docs + host deployment

**Files:**
- Modify: `README.md`, `docs/SETUP.md`

- [ ] **Step 1: Update README.md** — rename the CLUSTER references to NAMESPACES (code-org bullet for `cluster_screen.py` → describe namespace aggregation; rotation section variables → `NAMESPACES_SCREEN_SECONDS`, `NS_ROTATE_SECONDS`; note visual styles RADIAL/GRAPH/TEXT/LINE_GRAPH borrowed from `turing-smart-screen-python`).

- [ ] **Step 2: Update docs/SETUP.md** — replace `CLUSTER_SCREEN_SECONDS`/`DEPLOY_ROTATE_SECONDS` rows with `NAMESPACES_SCREEN_SECONDS`/`NS_ROTATE_SECONDS` and the "Rotação entre telas" text describing namespaces + `kubectl get ns`.

- [ ] **Step 3: Run smoke tests once more**

Run: `.venv/bin/python -m unittest tests/smoke_test.py -v`
Expected: all PASS.

- [ ] **Step 4: Commit**

```bash
git add README.md docs/SETUP.md
git commit -m "docs: document namespace screen and rotation variables"
```

- [ ] **Step 5: Manual host deployment note (not automated)**

After push to `main`, the Gitea pipeline deploys via rsync (excludes `.env`). Add new vars to host `.env` and restart:

```bash
ssh homelab 'cat >> /home/homelab/tss/.env << "EOF"

NAMESPACES_SCREEN_SECONDS=40
NS_ROTATE_SECONDS=5
EOF
sudo systemctl restart tss-my-layouts.service'
```

Verify:

```bash
ssh homelab 'systemctl is-active tss-my-layouts.service && journalctl -u tss-my-layouts.service --since "2 minutes ago" --no-pager | tail -20'
```

Expected: `active`, no import errors; physical display alternates RESOURCES/NAMESPACES.