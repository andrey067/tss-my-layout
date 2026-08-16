#!/usr/bin/env python3
"""Smoke test: import all modules and render frames without a physical display."""

import os
import subprocess
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cluster_screen as cs

from cluster_screen import (
    ClusterDeployment,
    ClusterScreen,
    NamespaceInfo,
    aggregate_namespaces,
    deployment_status,
    draw_radial_gauge,
    fmt_uptime,
    merge,
    namespace_status,
    parse_deployments,
    parse_node_allocatable,
    parse_namespaces,
    parse_pods,
    parse_pods_by_namespace,
    parse_top_pods,
    parse_cpu,
    parse_mem,
    render_cluster_frame,
    render_cluster_offline,
    render_namespace_frame,
    render_namespace_offline,
)
from layout import render_calibration_frame, render_orientation_frame
from system_resource import render_resources_frame
from shared import GREEN, W, H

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
        from PIL import ImageDraw
        img = new_frame()
        draw = ImageDraw.Draw(img)
        draw_radial_gauge(draw, 90, 90, 60, 12, 50.0, GREEN, "50%")
        self.assertEqual(img.size, (W, H))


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


class RenderSmokeTests(unittest.TestCase):
    def test_resources_frame_size(self):
        stats = {
            "cpu": 12.5,
            "mem_pct": 40.0,
            "temp": 45.0,
            "disk_pct": 55.0,
            "net_sent": 1000,
            "net_recv": 2000,
            "uptime": 3600,
        }
        img = render_resources_frame(stats, [1.0, 2.0, 3.0])
        self.assertEqual(img.size, (W, H))

    def test_calibration_frame_size(self):
        img = render_calibration_frame()
        self.assertEqual(img.size, (W, H))

    def test_orientation_frame_size(self):
        img = render_orientation_frame()
        self.assertEqual(img.size, (W, H))

    def test_import_modules(self):
        import shared  # noqa: F401
        import system_resource  # noqa: F401
        import layout  # noqa: F401
        import screen  # noqa: F401

        self.assertTrue(True)


if __name__ == "__main__":
    unittest.main()
