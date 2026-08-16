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
