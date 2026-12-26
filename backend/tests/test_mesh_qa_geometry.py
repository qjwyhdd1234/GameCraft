"""Headless Blender geometry QA connectivity & floating-island regression tests (P1-01)."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from gas.engines.blender_runner import find_blender_exe, find_mesh_qa_script, _run_blender_popen


_HARNESS = r"""
import json, math, runpy, sys
import bpy
from pathlib import Path

argv = sys.argv[sys.argv.index("--") + 1:]
qa_path, out_path = argv[0], argv[1]
qa = runpy.run_path(qa_path)
audit = qa["audit_deliverable"]

def reset():
    bpy.ops.wm.read_factory_settings(use_empty=True)

def add_box(name, dims, loc, rot=(0.0, 0.0, 0.0)):
    bpy.ops.mesh.primitive_cube_add(size=1.0, location=loc, rotation=rot)
    o = bpy.context.active_object
    o.name = name
    o.scale = dims
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    return o

def add_uv_sphere(name, radius, loc, segs=32, rings=24):
    bpy.ops.mesh.primitive_uv_sphere_add(segments=segs, ring_count=rings, radius=radius, location=loc)
    o = bpy.context.active_object
    o.name = name
    return o

def add_unapplied_box(name, dims, loc):
    bpy.ops.mesh.primitive_cube_add(size=1.0, location=loc)
    o = bpy.context.active_object
    o.name = name
    o.scale = dims
    return o

def run_case(fn):
    reset()
    objs = fn()
    return audit(objs, profile="game")

results = {}

# 1. Crossed thin bars (intersecting in mid-span; corners far apart)
results["cross"] = run_case(lambda: [
    add_box("bar_x", (2.0, 0.24, 0.20), (0.0, 0.0, 0.0)),
    add_box("bar_y", (0.17, 2.0, 0.16), (0.0, 0.0, 0.0)),
])

# 2. Flush face-to-face crossed bars (no triangle overlap, corners outside each other's face)
results["touch"] = run_case(lambda: [
    add_box("bar_x", (2.0, 0.24, 0.20), (0.0, 0.0, 0.0)),
    add_box("bar_y", (0.17, 2.0, 0.20), (0.0, 0.0, 0.20)),
])

# 3. Separated bars (clear air gap)
results["separate"] = run_case(lambda: [
    add_box("bar_x", (2.0, 0.24, 0.20), (0.0, 0.0, 0.0)),
    add_box("bar_y", (0.17, 2.0, 0.20), (0.0, 0.0, 3.0)),
])

# 4. Tolerance boundaries (diagonal ~ 3.46 for (2,2,2), tol = diag*0.002 ~ 0.0069, gap = diag*0.01 ~ 0.0346)
# Inside tolerance: gap = 0.002 < tol -> connected (0 floating, 0 gap)
results["tol_inside"] = run_case(lambda: [
    add_box("a", (2.0, 1.0, 1.0), (0.0, 0.0, 0.0)),
    add_box("b", (2.0, 1.0, 1.0), (0.0, 0.0, 1.002)),
])
# Outside floating gap: gap = 0.12 > gap -> floating error
results["tol_outside_floating"] = run_case(lambda: [
    add_box("a", (2.0, 1.0, 1.0), (0.0, 0.0, 0.0)),
    add_box("b", (2.0, 1.0, 1.0), (0.0, 0.0, 1.12)),
])

# 5. Rotated intersecting cross bars (45 deg yaw)
results["rotated_cross"] = run_case(lambda: [
    add_box("bar_x", (2.0, 0.20, 0.20), (0.0, 0.0, 0.0), rot=(0.0, 0.0, math.radians(30))),
    add_box("bar_y", (0.18, 2.2, 0.18), (0.0, 0.0, 0.0), rot=(0.0, 0.0, math.radians(-15))),
])

# 6. Order independence: swap object creation order & reverse mesh vertex order on touch case
def make_touch_reversed():
    b2 = add_box("bar_y", (0.17, 2.0, 0.20), (0.0, 0.0, 0.20))
    b1 = add_box("bar_x", (2.0, 0.24, 0.20), (0.0, 0.0, 0.0))
    return [b2, b1]
results["touch_swapped"] = run_case(make_touch_reversed)

# 7. High vertex count (>500 vertices) touching near opposite poles
results["high_vert_touch"] = run_case(lambda: [
    add_uv_sphere("s1", 1.0, (0.0, 0.0, 0.0), segs=32, rings=24),   # ~706 verts
    add_uv_sphere("s2", 0.6, (1.599, 0.0, 0.0), segs=32, rings=24), # kissing at x=1.0
])

# 8. Full containment: small closed cube completely enclosed inside larger closed cube
results["contained"] = run_case(lambda: [
    add_box("outer", (3.0, 3.0, 3.0), (0.0, 0.0, 0.0)),
    add_box("inner", (0.5, 0.5, 0.5), (0.0, 0.0, 0.0)),
])

# 9. Detached connected group: two touching bars far away from main block must still report floating!
results["detached_group"] = run_case(lambda: [
    add_box("main", (3.0, 3.0, 3.0), (0.0, 0.0, 0.0)),
    add_box("frag_a", (0.5, 0.5, 0.5), (6.0, 0.0, 0.0)),
    add_box("frag_b", (0.5, 0.5, 0.5), (6.5, 0.0, 0.0)),
])

# 10. Z-fighting still strictly caught (coplanar overlapping boxes)
results["z_fighting"] = run_case(lambda: [
    add_box("z1", (2.0, 2.0, 0.5), (0.0, 0.0, 0.0)),
    add_box("z2", (1.2, 1.2, 0.5), (0.0, 0.0, 0.0)),
])

# 11. Unapplied scale still strictly caught
results["unapplied_scale"] = run_case(lambda: [
    add_unapplied_box("scaled", (2.0, 1.0, 1.0), (0.0, 0.0, 0.0)),
])

Path(out_path).write_text(json.dumps(results, indent=2), encoding="utf-8")
"""


def _floating_errors(rep: dict) -> list[str]:
    return [e for e in rep.get("errors") or [] if "floating part" in e]


class TestMeshQaGeometry(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.blender = find_blender_exe()
        except FileNotFoundError:
            raise unittest.SkipTest("Blender executable not installed")
        cls.qa_script = find_mesh_qa_script()
        if cls.qa_script is None:
            raise unittest.SkipTest("mesh_qa_audit.py not found")

        cls._tmp = tempfile.TemporaryDirectory(prefix="gc_mesh_qa_geom_")
        tmp = Path(cls._tmp.name)
        harness_path = tmp / "harness.py"
        out_path = tmp / "results.json"
        harness_path.write_text(_HARNESS, encoding="utf-8")
        cmd = [
            cls.blender,
            "-b",
            "--factory-startup",
            "--python-exit-code",
            "1",
            "-P",
            str(harness_path),
            "--",
            str(cls.qa_script),
            str(out_path),
        ]
        rc, stdout, stderr = _run_blender_popen(cmd, cwd=tmp, timeout=120)
        if rc != 0 or not out_path.is_file():
            raise RuntimeError(f"Blender QA harness failed (rc={rc}): {stderr or stdout}")
        cls.results = json.loads(out_path.read_text(encoding="utf-8"))

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "_tmp"):
            cls._tmp.cleanup()

    def test_cross_bars_connected(self):
        rep = self.results["cross"]
        self.assertEqual(_floating_errors(rep), [], rep["errors"])
        self.assertEqual(rep["contact_relations"]["intersecting"], 1)

    def test_flush_touch_bars_connected(self):
        rep = self.results["touch"]
        self.assertEqual(_floating_errors(rep), [], rep["errors"])
        self.assertEqual(rep["contact_relations"]["touching"], 1)

    def test_separated_bars_flagged_floating(self):
        rep = self.results["separate"]
        self.assertEqual(len(_floating_errors(rep)), 1, rep["errors"])
        self.assertEqual(rep["contact_relations"]["separated"], 1)

    def test_tolerance_boundaries(self):
        self.assertEqual(_floating_errors(self.results["tol_inside"]), [])
        self.assertEqual(len(_floating_errors(self.results["tol_outside_floating"])), 1)

    def test_rotated_cross_and_order_swap(self):
        self.assertEqual(_floating_errors(self.results["rotated_cross"]), [])
        self.assertEqual(_floating_errors(self.results["touch_swapped"]), [])

    def test_high_vertex_count_touch(self):
        self.assertEqual(_floating_errors(self.results["high_vert_touch"]), [])

    def test_contained_closed_shell_connected(self):
        rep = self.results["contained"]
        self.assertEqual(_floating_errors(rep), [], rep["errors"])
        self.assertEqual(rep["contact_relations"]["contained"], 1)

    def test_detached_connected_group_still_flagged(self):
        rep = self.results["detached_group"]
        self.assertEqual(len(_floating_errors(rep)), 1, rep["errors"])

    def test_existing_strict_gates_preserved(self):
        zf = self.results["z_fighting"]
        self.assertTrue(any("z-fighting" in e for e in zf["errors"]), zf["errors"])
        sc = self.results["unapplied_scale"]
        self.assertTrue(any("unapplied scale" in e for e in sc["errors"]), sc["errors"])


if __name__ == "__main__":
    unittest.main()
