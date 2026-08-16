# Cluster Screen Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a dynamic CLUSTER screen to the tss 3.5" dashboard that rotates through every Kubernetes deployment (one at a time) showing replicas, restarts, CPU/mem, and error reason, without ever blocking if the deployment list changes.

**Architecture:** New `cluster_screen.py` with pure parsers (`parse_deployments`, `parse_pods`, `parse_top_pods`, `parse_node_allocatable`) fed by `kubectl` subprocess output, a `merge()` that joins deployment/pod/top data, and a `ClusterScreen` class holding rotation state. `screen.py` alternates Resources ⇄ Cluster using time budgets. `render_cluster_frame()` draws one deployment per frame (480×320) reusing `shared.py` helpers.

**Tech Stack:** Python 3.8+, stdlib (`subprocess`, `json`, `time`, `datetime`, `dataclasses`), Pillow, existing `shared.py` helpers. No new dependencies.

## Global Constraints

- Python 3.8+ compatible (no match statements, no `str.removeprefix`).
- Line length ≤ 100; ruff config `select = ["E4", "E7", "E9", "F"]`, ignore `E701`.
- Never call `kubectl` at import time — only inside `collect_cluster()`.
- All `kubectl` calls must have a `timeout=`.
- Tests run via `python -m unittest tests/smoke_test.py -v` (no pytest, no mocks framework — use unittest).
- No new requirements in `requirements.txt`.
- Reuse drawing helpers from `shared.py` (`new_frame`, `draw_bar`, `draw_corners`, `truncate`, `usage_color`, fonts, palette constants).
- Env vars added to `.env.example`: `RESOURCES_SCREEN_SECONDS`, `CLUSTER_SCREEN_SECONDS`, `DEPLOY_ROTATE_SECONDS`.
- Cluster env vars must default sensibly when unset (20 / 40 / 5).
- Deploy excludes `.env`; new env vars must also be added manually to the host `.env` (final task).

---

### Task 1: Pure parsers for kubectl JSON output

**Files:**
- Create: `cluster_screen.py`
- Test: `tests/smoke_test.py`

**Interfaces:**
- Consumes: nothing (stdlib only).
- Produces (used by Tasks 2–5):
  - `parse_deployments(json_str: str) -> list[dict]` — each dict: `{"namespace", "name", "ready", "available", "replicas", "conditions"}` where `conditions` is `dict[type, {"status", "reason"}]`. Sorted by `(namespace, name)`.
  - `parse_pods(pods_json: str, rs_json: str) -> dict[pod_name, tuple[workload_name, restarts, created_ts, error_reason]]` — maps pod → owning Deployment/StatefulSet/DaemonSet/Job via ReplicaSet ownerReferences.
  - `parse_top_pods(text: str) -> dict[pod_name, tuple[cpu_m, mem_mi]]`
  - `parse_node_allocatable(node_json: str) -> tuple[cpu_m, mem_mi]`
  - `parse_mem(s: str) -> int` (MiB), `parse_cpu(s: str) -> int` (millicores) — small helpers reused by merge logic.

- [ ] **Step 1: Write the failing tests** — append to `tests/smoke_test.py`:

```python
from cluster_screen import (
    parse_deployments,
    parse_pods,
    parse_top_pods,
    parse_node_allocatable,
    parse_cpu,
    parse_mem,
)

DEPLOY_JSON = """{
  "items": [
    {"metadata": {"name": "b-app", "namespace": "ns2"},
     "spec": {"replicas": 2},
     "status": {"readyReplicas": 1, "availableReplicas": 1,
       "conditions": [{"type": "Available", "status": "False", "reason": "MinimumReplicasUnavailable"},
                      {"type": "Progressing", "status": "True", "reason": "ReplicaSetUpdated"}]}},
    {"metadata": {"name": "a-app", "namespace": "ns1"},
     "spec": {"replicas": 1},
     "status": {"readyReplicas": 1, "availableReplicas": 1,
       "conditions": [{"type": "Available", "status": "True", "reason": "MinimumReplicasAvailable"}]}}
  ]
}"""

PODS_JSON = """{
  "items": [
    {"metadata": {"name": "a-app-abc12-pod1", "namespace": "ns1",
      "creationTimestamp": "2026-08-16T10:00:00Z",
      "ownerReferences": [{"kind": "ReplicaSet", "name": "a-app-abc12"}]},
     "status": {"containerStatuses": [
       {"restartCount": 3, "state": {"running": {}}}]}},
    {"metadata": {"name": "b-app-def34-pod1", "namespace": "ns2",
      "creationTimestamp": "2026-08-15T09:00:00Z",
      "ownerReferences": [{"kind": "ReplicaSet", "name": "b-app-def34"}]},
     "status": {"containerStatuses": [
       {"restartCount": 1, "state": {"waiting": {"reason": "ImagePullBackOff"}}}]}},
    {"metadata": {"name": "db-0", "namespace": "ns3",
      "creationTimestamp": "2026-08-14T08:00:00Z",
      "ownerReferences": [{"kind": "StatefulSet", "name": "db"}]},
     "status": {"containerStatuses": [{"restartCount": 0, "state": {"running": {}}}]}}
  ]
}"""

RS_JSON = """{
  "items": [
    {"metadata": {"name": "a-app-abc12",
      "ownerReferences": [{"kind": "Deployment", "name": "a-app"}]}},
    {"metadata": {"name": "b-app-def34",
      "ownerReferences": [{"kind": "Deployment", "name": "b-app"}]}}
  ]
}"""

TOP_TEXT = """NAMESPACE  NAME            CPU(cores)  MEMORY(bytes)
ns1        a-app-abc12-pod1  42m         512Mi
ns2        b-app-def34-pod1  1m          26Mi
"""

NODE_JSON = """{"items": [{"status": {"allocatable": {"cpu": "4", "memory": "15772376Ki"}}}]}"""


class ClusterParsingTests(unittest.TestCase):
    def test_parse_deployments_sorted(self):
        deps = parse_deployments(DEPLOY_JSON)
        self.assertEqual([d["name"] for d in deps], ["a-app", "b-app"])
        self.assertEqual(deps[0]["ready"], 1)
        self.assertEqual(deps[0]["available"], 1)
        self.assertEqual(deps[1]["replicas"], 2)
        self.assertEqual(deps[1]["conditions"]["Available"]["reason"], "MinimumReplicasUnavailable")

    def test_parse_pods_maps_rs_to_deployment(self):
        pods = parse_pods(PODS_JSON, RS_JSON)
        self.assertEqual(pods["a-app-abc12-pod1"][0], "a-app")
        self.assertEqual(pods["a-app-abc12-pod1"][1], 3)
        self.assertEqual(pods["a-app-abc12-pod1"][2], "2026-08-16T10:00:00Z")
        self.assertEqual(pods["a-app-abc12-pod1"][3], "")
        self.assertEqual(pods["b-app-def34-pod1"][3], "ImagePullBackOff")
        self.assertEqual(pods["db-0"][0], "db")

    def test_parse_top_pods(self):
        top = parse_top_pods(TOP_TEXT)
        self.assertEqual(top["a-app-abc12-pod1"], (42, 512))
        self.assertEqual(top["b-app-def34-pod1"], (1, 26))

    def test_parse_node_allocatable(self):
        self.assertEqual(parse_node_allocatable(NODE_JSON), (4000, 15402))

    def test_parse_units(self):
        self.assertEqual(parse_cpu("42m"), 42)
        self.assertEqual(parse_cpu("2"), 2000)
        self.assertEqual(parse_cpu("<unknown>"), 0)
        self.assertEqual(parse_mem("512Mi"), 512)
        self.assertEqual(parse_mem("1Gi"), 1024)
        self.assertEqual(parse_mem("15772376Ki"), 15402)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m unittest tests/smoke_test.py -v`
Expected: `ModuleNotFoundError: No module named 'cluster_screen'`

- [ ] **Step 3: Implement parsers** — create `cluster_screen.py`:

```python
#!/usr/bin/env python3
"""Cluster screen: collect and render Kubernetes deployment status."""

import json
import os
import subprocess
import time
from dataclasses import dataclass, field
from datetime import datetime

from PIL import ImageDraw

from shared import (
    BORDER,
    CYAN,
    FONT_BIG,
    FONT_DATA,
    FONT_SMALL,
    FONT_TINY,
    GREEN,
    GREEN_DIM,
    ORANGE,
    PURPLE,
    PURPLE_DIM,
    RED,
    WHITE_DIM,
    W,
    H,
    draw_bar,
    draw_corners,
    new_frame,
    truncate,
    usage_color,
)
from system_resource import get_version


def parse_cpu(s):
    """Parse millicore value: '42m' -> 42, '2' -> 2000, '<unknown>' -> 0."""
    s = (s or "").strip()
    if s.endswith("m"):
        try:
            return int(s[:-1])
        except ValueError:
            return 0
    try:
        return int(float(s) * 1000)
    except ValueError:
        return 0


def parse_mem(s):
    """Parse memory to MiB: '512Mi' -> 512, '1Gi' -> 1024, '15772376Ki' -> 15402."""
    s = (s or "").strip()
    for suffix, mult in (("Ti", 1048576), ("Gi", 1024), ("Mi", 1), ("Ki", 1.0 / 1024)):
        if s.endswith(suffix):
            try:
                return int(float(s[: -len(suffix)]) * mult)
            except ValueError:
                return 0
    try:
        return int(float(s) / 1048576)
    except ValueError:
        return 0


def parse_deployments(json_str):
    data = json.loads(json_str)
    out = []
    for item in data.get("items", []):
        spec = item.get("spec", {})
        status = item.get("status", {})
        conditions = {}
        for cond in status.get("conditions", []):
            conditions[cond.get("type")] = {
                "status": cond.get("status"),
                "reason": cond.get("reason"),
            }
        out.append({
            "namespace": item["metadata"]["namespace"],
            "name": item["metadata"]["name"],
            "ready": int(status.get("readyReplicas", 0) or 0),
            "available": int(status.get("availableReplicas", 0) or 0),
            "replicas": int(spec.get("replicas", 0) or 0),
            "conditions": conditions,
        })
    out.sort(key=lambda d: (d["namespace"], d["name"]))
    return out


def parse_pods(pods_json, rs_json):
    rs_owner = {}
    for rs in json.loads(rs_json).get("items", []):
        for ref in rs.get("metadata", {}).get("ownerReferences", []):
            if ref.get("kind") == "Deployment":
                rs_owner[rs["metadata"]["name"]] = ref["name"]
    result = {}
    for pod in json.loads(pods_json).get("items", []):
        meta = pod.get("metadata", {})
        pod_name = meta.get("name")
        workload = None
        for ref in meta.get("ownerReferences", []):
            kind = ref.get("kind")
            if kind == "ReplicaSet":
                workload = rs_owner.get(ref["name"])
            elif kind in ("Deployment", "StatefulSet", "DaemonSet", "Job", "CronJob"):
                workload = ref["name"]
            if workload:
                break
        if not workload:
            continue
        restarts = 0
        reason = ""
        for cstatus in pod.get("status", {}).get("containerStatuses", []):
            restarts += int(cstatus.get("restartCount", 0) or 0)
            if not reason:
                waiting = cstatus.get("state", {}).get("waiting", {})
                reason = waiting.get("reason", "")
        result[pod_name] = (workload, restarts, meta.get("creationTimestamp", ""), reason)
    return result


def parse_top_pods(text):
    result = {}
    for line in (text or "").splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        if parts[0] == "NAMESPACE":
            continue
        result[parts[1]] = (parse_cpu(parts[2]), parse_mem(parts[3]))
    return result


def parse_node_allocatable(node_json):
    nodes = json.loads(node_json).get("items", [])
    if not nodes:
        return 0, 0
    alloc = nodes[0].get("status", {}).get("allocatable", {})
    return parse_cpu(alloc.get("cpu", "0")), parse_mem(alloc.get("memory", "0"))
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m unittest tests/smoke_test.py -v`
Expected: all `ClusterParsingTests` PASS, existing tests PASS.

- [ ] **Step 5: Commit**

```bash
git add cluster_screen.py tests/smoke_test.py
git commit -m "feat(cluster): add kubectl output parsers"
```

---

### Task 2: ClusterDeployment model, merge, status/uptime helpers

**Files:**
- Modify: `cluster_screen.py` (append)
- Test: `tests/smoke_test.py`

**Interfaces:**
- Consumes: `parse_deployments`, `parse_pods`, `parse_top_pods`, `parse_node_allocatable` from Task 1.
- Produces (used by Tasks 3–5):
  - `@dataclass ClusterDeployment` with fields: `namespace, name, ready, available, replicas, restarts, cpu_m, mem_mi, node_cpu_m, node_mem_mi, created, error_reason, conditions`.
  - `merge(deployments, pods, top, node_cpu_m, node_mem_mi) -> list[ClusterDeployment]`
  - `deployment_status(d: ClusterDeployment) -> tuple[str, tuple]` → `("READY", GREEN)`, `("PROGRESSING", ORANGE)`, or `("DEGRADED", RED)`.
  - `fmt_uptime(seconds: int) -> str`

- [ ] **Step 1: Write the failing tests** — append to `tests/smoke_test.py`:

```python
from cluster_screen import (
    ClusterDeployment,
    deployment_status,
    fmt_uptime,
    merge,
)

MERGE_DEPS = [
    {"namespace": "ns1", "name": "a-app", "ready": 1, "available": 1, "replicas": 1,
     "conditions": {"Available": {"status": "True", "reason": "MinimumReplicasAvailable"}}},
    {"namespace": "ns2", "name": "b-app", "ready": 0, "available": 0, "replicas": 2,
     "conditions": {"Available": {"status": "False", "reason": "MinimumReplicasUnavailable"}}},
]
MERGE_PODS = {
    "a-app-abc12-pod1": ("a-app", 3, "2026-08-16T10:00:00Z", ""),
    "b-app-def34-pod1": ("b-app", 1, "2026-08-15T09:00:00Z", "ImagePullBackOff"),
}
MERGE_TOP = {
    "a-app-abc12-pod1": (42, 512),
    "b-app-def34-pod1": (1, 26),
}


class ClusterMergeTests(unittest.TestCase):
    def test_merge_joins_all_sources(self):
        rows = merge(MERGE_DEPS, MERGE_PODS, MERGE_TOP, 4000, 15402)
        a = rows[0]
        self.assertEqual(a.name, "a-app")
        self.assertEqual(a.restarts, 3)
        self.assertEqual(a.cpu_m, 42)
        self.assertEqual(a.mem_mi, 512)
        self.assertEqual(a.node_cpu_m, 4000)
        self.assertEqual(a.created, "2026-08-16T10:00:00Z")
        self.assertEqual(a.error_reason, "")

    def test_merge_captures_error_reason(self):
        rows = merge(MERGE_DEPS, MERGE_PODS, MERGE_TOP, 4000, 15402)
        self.assertEqual(rows[1].error_reason, "ImagePullBackOff")

    def test_status_helper(self):
        rows = merge(MERGE_DEPS, MERGE_PODS, MERGE_TOP, 4000, 15402)
        label, _ = deployment_status(rows[0])
        self.assertEqual(label, "READY")
        label, _ = deployment_status(rows[1])
        self.assertEqual(label, "DEGRADED")

    def test_fmt_uptime(self):
        self.assertEqual(fmt_uptime(9060), "↑ 2h31m")
        self.assertEqual(fmt_uptime(90000), "↑ 1d1h")
        self.assertEqual(fmt_uptime(90), "↑ 1m")
        self.assertEqual(fmt_uptime(0), "↑ --")
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m unittest tests/smoke_test.py -v`
Expected: FAIL with `ImportError: cannot import name 'ClusterDeployment'`

- [ ] **Step 3: Implement model and helpers** — append to `cluster_screen.py`:

```python
@dataclass
class ClusterDeployment:
    namespace: str
    name: str
    ready: int
    available: int
    replicas: int
    restarts: int
    cpu_m: int
    mem_mi: int
    node_cpu_m: int
    node_mem_mi: int
    created: str = ""
    error_reason: str = ""
    conditions: dict = field(default_factory=dict)


def _cpu_pct(cpu_m, node_cpu_m):
    return (cpu_m / node_cpu_m * 100) if node_cpu_m else 0


def _mem_pct(mem_mi, node_mem_mi):
    return (mem_mi / node_mem_mi * 100) if node_mem_mi else 0


def merge(deployments, pods, top, node_cpu_m, node_mem_mi):
    agg = {}
    for pod_name, (workload, restarts, created, reason) in pods.items():
        entry = agg.setdefault(workload, {"restarts": 0, "created": "", "reason": "", "cpu_m": 0, "mem_mi": 0})
        entry["restarts"] += restarts
        if created and (not entry["created"] or created < entry["created"]):
            entry["created"] = created
        if reason and not entry["reason"]:
            entry["reason"] = reason
    for pod_name, (cpu_m, mem_mi) in top.items():
        info = pods.get(pod_name)
        if info:
            agg[info[0]]["cpu_m"] += cpu_m
            agg[info[0]]["mem_mi"] += mem_mi
    out = []
    for d in deployments:
        a = agg.get(d["name"], {})
        out.append(ClusterDeployment(
            namespace=d["namespace"],
            name=d["name"],
            ready=d["ready"],
            available=d["available"],
            replicas=d["replicas"],
            conditions=d["conditions"],
            restarts=a.get("restarts", 0),
            cpu_m=a.get("cpu_m", 0),
            mem_mi=a.get("mem_mi", 0),
            node_cpu_m=node_cpu_m,
            node_mem_mi=node_mem_mi,
            created=a.get("created", ""),
            error_reason=a.get("reason", ""),
        ))
    return out


def deployment_status(d):
    if d.replicas > 0 and d.available >= d.replicas:
        return "READY", GREEN
    avail = d.conditions.get("Available", {})
    if avail.get("status") == "False":
        return "DEGRADED", RED
    prog = d.conditions.get("Progressing", {})
    if prog.get("status") == "False":
        return "DEGRADED", RED
    if d.available > 0:
        return "PROGRESSING", ORANGE
    return "DEGRADED", RED


def fmt_uptime(seconds):
    seconds = int(seconds)
    if seconds <= 0:
        return "↑ --"
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    if days:
        return f"↑ {days}d{hours:02d}h"
    if hours:
        return f"↑ {hours}h{minutes:02d}m"
    return f"↑ {minutes}m"
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m unittest tests/smoke_test.py -v`
Expected: all `ClusterMergeTests` PASS, previous tests PASS.

- [ ] **Step 5: Commit**

```bash
git add cluster_screen.py tests/smoke_test.py
git commit -m "feat(cluster): add ClusterDeployment model and merge"
```

---

### Task 3: Frame rendering (per-deployment + offline)

**Files:**
- Modify: `cluster_screen.py` (append)
- Test: `tests/smoke_test.py`

**Interfaces:**
- Consumes: `ClusterDeployment`, `deployment_status`, `fmt_uptime`, `_cpu_pct`, `_mem_pct`, `get_version` from Tasks 1–2.
- Produces (used by Task 4):
  - `render_cluster_frame(deploy: ClusterDeployment, idx: int, total: int, version: str) -> Image.Image`
  - `render_cluster_offline(reason: str, version: str) -> Image.Image`

- [ ] **Step 1: Write the failing tests** — append to `tests/smoke_test.py`:

```python
from cluster_screen import (
    render_cluster_frame,
    render_cluster_offline,
)


class ClusterRenderTests(unittest.TestCase):
    def setUp(self):
        self.deploy = ClusterDeployment(
            namespace="docs", name="docs-site", ready=1, available=1,
            replicas=1, restarts=4, cpu_m=42, mem_mi=512,
            node_cpu_m=4000, node_mem_mi=15402, created="2026-08-16T10:00:00Z",
            error_reason="", conditions={"Available": {"status": "True", "reason": "MinimumReplicasAvailable"}},
        )

    def test_render_cluster_frame_size(self):
        img = render_cluster_frame(self.deploy, 3, 27, "v1.2.0")
        self.assertEqual(img.size, (W, H))

    def test_render_degraded_with_reason(self):
        d = ClusterDeployment(
            namespace="docs", name="docs-site", ready=0, available=0,
            replicas=1, restarts=4, cpu_m=0, mem_mi=0,
            node_cpu_m=4000, node_mem_mi=15402, created="2026-08-15T09:00:00Z",
            error_reason="ImagePullBackOff",
            conditions={"Available": {"status": "False", "reason": "MinimumReplicasUnavailable"}},
        )
        img = render_cluster_frame(d, 1, 2, "v1.2.0")
        self.assertEqual(img.size, (W, H))

    def test_render_offline_size(self):
        img = render_cluster_offline("deploy: unable to connect", "v1.2.0")
        self.assertEqual(img.size, (W, H))
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m unittest tests/smoke_test.py -v`
Expected: FAIL with `ImportError: cannot import name 'render_cluster_frame'`

- [ ] **Step 3: Implement render functions** — append to `cluster_screen.py`:

```python
def _header(draw, version):
    draw.rectangle([8, 6, W - 9, 8], fill=PURPLE)
    draw.text((10, 10), "CLUSTER", fill=PURPLE, font=FONT_BIG)
    draw.text((145, 14), version, fill=GREEN, font=FONT_TINY)
    draw.rectangle([8, 34, W - 9, 35], fill=PURPLE_DIM)


def _uptime_seconds(created):
    if not created:
        return 0
    try:
        ts = datetime.fromisoformat(created.replace("Z", "+00:00"))
        return max(0, int(time.time() - ts.timestamp()))
    except ValueError:
        return 0


def render_cluster_frame(deploy, idx, total, version):
    img = new_frame()
    draw = ImageDraw.Draw(img)
    _header(draw, version)

    label, color = deployment_status(deploy)
    name = truncate(deploy.name, FONT_BIG, 220, draw)
    draw.text((18, 50), name, fill=color, font=FONT_BIG)
    draw.text((300, 56), f"[{label}]", fill=color, font=FONT_SMALL)
    draw.text((428, 56), f"{idx}/{total}", fill=WHITE_DIM, font=FONT_SMALL)
    draw.text((18, 78), f"ns: {deploy.namespace}", fill=WHITE_DIM, font=FONT_SMALL)

    replica_pct = (deploy.available / deploy.replicas * 100) if deploy.replicas else 0
    draw.text((18, 96), f"{deploy.ready}/{deploy.replicas}", fill=color, font=FONT_DATA)
    draw.text((78, 96), "AVAIL", fill=WHITE_DIM, font=FONT_TINY)
    draw_bar(draw, 150, 98, 300, 10, replica_pct, color)

    cpu_pct = _cpu_pct(deploy.cpu_m, deploy.node_cpu_m)
    draw.text((18, 128), f"{deploy.cpu_m}m", fill=CYAN, font=FONT_DATA)
    draw.text((78, 128), f"{cpu_pct:.0f}%", fill=usage_color(cpu_pct), font=FONT_DATA)
    draw_bar(draw, 150, 130, 300, 10, cpu_pct, usage_color(cpu_pct))

    mem_pct = _mem_pct(deploy.mem_mi, deploy.node_mem_mi)
    draw.text((18, 160), f"{deploy.mem_mi}Mi", fill=CYAN, font=FONT_DATA)
    draw.text((78, 160), f"{mem_pct:.0f}%", fill=usage_color(mem_pct), font=FONT_DATA)
    draw_bar(draw, 150, 162, 300, 10, mem_pct, usage_color(mem_pct))

    restarts = deploy.restarts
    restart_color = RED if restarts >= 5 else (ORANGE if restarts >= 1 else GREEN)
    draw.text((18, 192), str(restarts), fill=restart_color, font=FONT_DATA)
    draw.text((42, 192), "RESTARTS", fill=WHITE_DIM, font=FONT_TINY)
    draw_bar(draw, 150, 194, 300, 10, min(restarts, 10) / 10 * 100, restart_color)
    draw.text((368, 192), fmt_uptime(_uptime_seconds(deploy.created)), fill=GREEN_DIM, font=FONT_TINY)

    reason = deploy.error_reason
    if not reason and deploy.available < deploy.replicas:
        reason = deploy.conditions.get("Progressing", {}).get("reason", "")
    if reason:
        draw.text((18, 226), f"\u26a0 {reason}", fill=RED, font=FONT_SMALL)

    draw_corners(draw)
    return img


def render_cluster_offline(reason, version):
    img = new_frame()
    draw = ImageDraw.Draw(img)
    _header(draw, version)
    draw.text((18, 60), "CLUSTER OFFLINE", fill=RED, font=FONT_BIG)
    if reason:
        draw.text((18, 100), truncate(reason, FONT_SMALL, W - 40, draw), fill=ORANGE, font=FONT_SMALL)
    draw_corners(draw)
    return img
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m unittest tests/smoke_test.py -v`
Expected: all `ClusterRenderTests` PASS, previous tests PASS.

- [ ] **Step 5: Commit**

```bash
git add cluster_screen.py tests/smoke_test.py
git commit -m "feat(cluster): render cluster deployment frames"
```

---

### Task 4: kubectl collector + ClusterScreen rotation class

**Files:**
- Modify: `cluster_screen.py` (append)
- Test: `tests/smoke_test.py`

**Interfaces:**
- Consumes: `merge`, parsers, `render_cluster_frame`, `render_cluster_offline`, `get_version` from Tasks 1–3.
- Produces (used by Task 5):
  - `collect_cluster() -> tuple[list[ClusterDeployment], str]` — returns `(deployments, "")` on success or `([], reason)` on any failure.
  - `class ClusterScreen` with `reset()`, `finished() -> bool`, `render() -> Image.Image`.

- [ ] **Step 1: Write the failing tests** — append to `tests/smoke_test.py`:

```python
import cluster_screen as cs


class ClusterScreenTests(unittest.TestCase):
    def test_collect_failure_returns_empty_and_reason(self):
        real_run = subprocess.run

        def fake_run(cmd, **kwargs):
            raise FileNotFoundError("kubectl not found")

        cs.subprocess.run = fake_run
        try:
            deps, err = cs.collect_cluster()
            self.assertEqual(deps, [])
            self.assertNotEqual(err, "")
        finally:
            cs.subprocess.run = real_run

    def test_rotation_advances_and_wraps(self):
        d = ClusterDeployment("ns", "a", 1, 1, 1, 0, 10, 100, 4000, 15402)
        screen = cs.ClusterScreen()
        screen.deployments = [d, d, d]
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
        screen = cs.ClusterScreen()
        screen.deployments = []
        screen.error = "top: metrics not available"
        screen._load_ts = time.time()
        img = screen.render()
        self.assertEqual(img.size, (W, H))
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m unittest tests/smoke_test.py -v`
Expected: FAIL with `AttributeError: module 'cluster_screen' has no attribute 'collect_cluster'`

- [ ] **Step 3: Implement collector and rotation class** — append to `cluster_screen.py`:

```python
def _run_kubectl(args, timeout=5):
    try:
        result = subprocess.run(["kubectl", *args], capture_output=True, text=True, timeout=timeout)
    except (subprocess.TimeoutExpired, OSError) as exc:
        return None, str(exc)
    if result.returncode != 0:
        return None, (result.stderr or result.stdout or "").strip()
    return result.stdout, ""


def collect_cluster():
    deps_out, err = _run_kubectl(["get", "deploy", "-A", "-o", "json"])
    if err:
        return [], f"deploy: {err}"
    pods_out, err = _run_kubectl(["get", "pods", "-A", "-o", "json"])
    if err:
        return [], f"pods: {err}"
    rs_out, err = _run_kubectl(["get", "rs", "-A", "-o", "json"])
    if err:
        return [], f"rs: {err}"
    top_out, err = _run_kubectl(["top", "pods", "-A", "--no-headers"])
    if err:
        return [], f"top: {err}"
    node_cpu_m, node_mem_mi = 0, 0
    node_out, err = _run_kubectl(["get", "nodes", "-o", "json"])
    if not err and node_out:
        node_cpu_m, node_mem_mi = parse_node_allocatable(node_out)
    deployments = parse_deployments(deps_out)
    pods = parse_pods(pods_out, rs_out)
    top = parse_top_pods(top_out)
    return merge(deployments, pods, top, node_cpu_m, node_mem_mi), ""


class ClusterScreen:
    def __init__(self):
        self.deployments = []
        self.error = ""
        self.idx = 0
        self._done = False
        self._load_ts = 0.0
        self._advance_ts = 0.0
        self._rotate_seconds = max(1.0, float(os.getenv("DEPLOY_ROTATE_SECONDS", "5")))
        self._scan_seconds = max(10.0, float(os.getenv("CLUSTER_SCREEN_SECONDS", "40")))
        self.version = get_version()

    def reset(self):
        self.deployments = []
        self.error = ""
        self.idx = 0
        self._done = False
        self._load_ts = 0.0
        self._advance_ts = 0.0

    def finished(self):
        return self._done

    def _load(self):
        self.deployments, self.error = collect_cluster()
        self._load_ts = time.time()
        self.idx = 0
        self._advance_ts = 0.0
        self._done = not bool(self.deployments)

    def _advance(self, now):
        if not self.deployments:
            return
        if self._advance_ts == 0.0:
            self._advance_ts = now
            return
        if now - self._advance_ts < self._rotate_seconds:
            return
        self._advance_ts = now
        self.idx += 1
        if self.idx >= len(self.deployments):
            self.idx = 0
            self._done = True

    def render(self):
        now = time.time()
        if not self.deployments:
            if now - self._load_ts >= 5.0:
                self._load()
            return render_cluster_offline(self.error, self.version)
        if now - self._load_ts >= self._scan_seconds:
            self._load()
        self._advance(now)
        deploy = self.deployments[self.idx]
        return render_cluster_frame(deploy, self.idx + 1, len(self.deployments), self.version)
```

Note: `test_rotation_advances_and_wraps` needs imports `subprocess` and `time` at the top of `tests/smoke_test.py`. Ensure Step 1's test file adds `import subprocess` and `import time` to the existing imports.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m unittest tests/smoke_test.py -v`
Expected: all `ClusterScreenTests` PASS, previous tests PASS.

- [ ] **Step 5: Lint + Commit**

Run: `.venv/bin/ruff check cluster_screen.py tests/smoke_test.py`
Expected: no findings.

```bash
git add cluster_screen.py tests/smoke_test.py
git commit -m "feat(cluster): add kubectl collector and rotation screen"
```

---

### Task 5: Integrate screen rotation in screen.py

**Files:**
- Modify: `screen.py` (lines 52-84, `run_dashboard`)
- Modify: `.env.example`
- Test: `tests/smoke_test.py`

**Interfaces:**
- Consumes: `ClusterScreen` from Task 4.
- Produces: nothing further — the dashboard now alternates Resources ⇄ Cluster.

- [ ] **Step 1: Write the failing test** — append to `tests/smoke_test.py`:

```python
from cluster_screen import ClusterScreen

class ScreenIntegrationTests(unittest.TestCase):
    def test_cluster_screen_constructs(self):
        s = ClusterScreen()
        self.assertIsInstance(s, ClusterScreen)

    def test_env_vars_have_defaults(self):
        import os
        os.environ.pop("DEPLOY_ROTATE_SECONDS", None)
        os.environ.pop("CLUSTER_SCREEN_SECONDS", None)
        os.environ.pop("RESOURCES_SCREEN_SECONDS", None)
        s = ClusterScreen()
        self.assertGreaterEqual(s._rotate_seconds, 1.0)
        self.assertGreaterEqual(s._scan_seconds, 10.0)
```

- [ ] **Step 2: Run tests to verify they pass (already pass)**

Run: `.venv/bin/python -m unittest tests/smoke_test.py -v`
Expected: new tests PASS (they only exercise defaults; the real change is in screen.py).

- [ ] **Step 3: Implement rotation** — edit `screen.py`, in `run_dashboard()`:

Replace this block (current lines 60-70):

```python
    resource_screen = SystemResourceScreen()

    screen = _new_screen()

    while True:
        if orientation_mode:
            frame = render_orientation_frame()
        elif calibration_mode:
            frame = render_calibration_frame()
        else:
            frame = resource_screen.render()
```

with:

```python
    resource_screen = SystemResourceScreen()
    cluster_screen = ClusterScreen()

    resources_seconds = max(5.0, float(os.getenv("RESOURCES_SCREEN_SECONDS", "20")))
    cluster_seconds = max(5.0, float(os.getenv("CLUSTER_SCREEN_SECONDS", "40")))

    screen = _new_screen()

    phase = "resources"
    phase_start = time.time()
    cluster_screen.reset()

    while True:
        if orientation_mode:
            frame = render_orientation_frame()
        elif calibration_mode:
            frame = render_calibration_frame()
        else:
            now = time.time()
            if phase == "resources":
                if now - phase_start >= resources_seconds:
                    phase = "cluster"
                    phase_start = now
                    cluster_screen.reset()
                frame = resource_screen.render()
            elif now - phase_start >= cluster_seconds or cluster_screen.finished():
                phase = "resources"
                phase_start = now
                frame = resource_screen.render()
            else:
                frame = cluster_screen.render()
```

Also update the import block at the top of `screen.py`:

```python
from cluster_screen import ClusterScreen
from system_resource import SystemResourceScreen
```

- [ ] **Step 4: Update `.env.example`** — append the new variables:

```bash
# Screen rotation (seconds)
RESOURCES_SCREEN_SECONDS=20
CLUSTER_SCREEN_SECONDS=40
DEPLOY_ROTATE_SECONDS=5
```

- [ ] **Step 5: Run full suite + lint**

Run: `.venv/bin/python -m unittest tests/smoke_test.py -v`
Expected: all tests PASS.

Run: `.venv/bin/ruff check .`
Expected: no findings.

- [ ] **Step 6: Commit**

```bash
git add screen.py .env.example tests/smoke_test.py
git commit -m "feat(cluster): alternate resources and cluster screens"
```

---

### Task 6: Docs + host deployment

**Files:**
- Modify: `README.md`, `docs/SETUP.md`

- [ ] **Step 1: Update README.md** — after the "Organização do código" section, add the new file and the rotation variables. Add `cluster_screen.py` to the code org list and document the three new env vars.

- [ ] **Step 2: Update docs/SETUP.md** — add a "Rotação entre telas" subsection under "Variáveis de Renderização" documenting `RESOURCES_SCREEN_SECONDS`, `CLUSTER_SCREEN_SECONDS`, `DEPLOY_ROTATE_SECONDS` and noting the CLUSTER screen reads `kubectl`.

- [ ] **Step 3: Run smoke tests once more**

Run: `.venv/bin/python -m unittest tests/smoke_test.py -v`
Expected: all PASS.

- [ ] **Step 4: Commit**

```bash
git add README.md docs/SETUP.md
git commit -m "docs: document cluster screen and rotation variables"
```

- [ ] **Step 5: Manual host deployment note (not automated)**

After the code is pushed to `main`, the Gitea pipeline deploys via rsync. Since `.env` is excluded from rsync, add the new vars to the host `.env` and restart:

```bash
ssh homelab 'cat >> /home/homelab/tss/.env << "EOF"

RESOURCES_SCREEN_SECONDS=20
CLUSTER_SCREEN_SECONDS=40
DEPLOY_ROTATE_SECONDS=5
EOF
sudo systemctl restart tss-my-layouts.service'
```

Verify on the host:

```bash
ssh homelab 'systemctl is-active tss-my-layouts.service && journalctl -u tss-my-layouts.service --since "2 minutes ago" --no-pager | tail -20'
```

Expected: `active`, no `ClusterScreen` import errors in journal. Confirm the physical 3.5" display alternates between RESOURCES and CLUSTER frames.
