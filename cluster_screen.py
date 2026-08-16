#!/usr/bin/env python3
"""Cluster screen: collect and render Kubernetes deployment status."""

import json
import os
import subprocess
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime

from PIL import ImageDraw

from shared import (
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
    draw_bar,
    draw_corners,
    draw_sparkline,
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


def parse_node_allocatable(node_json):
    nodes = json.loads(node_json).get("items", [])
    if not nodes:
        return 0, 0
    alloc = nodes[0].get("status", {}).get("allocatable", {})
    return parse_cpu(alloc.get("cpu", "0")), parse_mem(alloc.get("memory", "0"))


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


def namespace_status(info):
    if info.total_deploys == 0:
        return "INFO", WHITE_DIM
    if info.healthy_deploys == info.total_deploys:
        return "OK", GREEN
    return "DEGRADED", RED


def draw_radial_gauge(draw, cx, cy, radius, bar_width, pct, color, text=None):
    """Segmented radial gauge: pct in 0..100 (None -> empty track)."""
    bbox = [cx - radius, cy - radius, cx + radius, cy + radius]
    track_color = (40, 25, 70)
    for start in range(135, 405, 30):
        draw.arc(bbox, start, start + 22, fill=track_color, width=bar_width)
    if pct is None or pct <= 0:
        pass
    else:
        for start in range(135, 405, 30):
            seg_start = (start - 135) / 270.0 * 100.0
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


def render_namespace_frame(info, idx, total, version, sparkline=None):
    img = new_frame()
    draw = ImageDraw.Draw(img)
    _header_ns(draw, version)

    label, color = namespace_status(info)
    name = truncate(info.name, FONT_BIG, 200, draw)
    draw.text((18, 46), name, fill=color, font=FONT_BIG)
    draw.text((300, 50), f"[{label}]", fill=color, font=FONT_SMALL)
    draw.text((428, 50), f"{idx}/{total}", fill=WHITE_DIM, font=FONT_SMALL)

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

    draw.text((140, 52), f"DEPLOYS {info.healthy_deploys}/{info.total_deploys}", fill=GREEN if label != "DEGRADED" else RED, font=FONT_DATA)
    draw.text((140, 78), f"PODS    {info.ready_pods}/{info.total_pods}", fill=CYAN, font=FONT_DATA)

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
        return f"↑ {days}d{hours}h"
    if hours:
        return f"↑ {hours}h{minutes:02d}m"
    return f"↑ {minutes}m"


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
