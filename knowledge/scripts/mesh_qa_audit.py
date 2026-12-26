"""
mesh_qa_audit.py: Deterministic headless Blender 5.x QA gate for AI agents.

Runs inside Blender (headless or live):
  blender -b asset.blend --factory-startup --python-exit-code 1 \
    -P mesh_qa_audit.py -- --objects Body Head --profile game --json qa.json

  blender -b --factory-startup --python-exit-code 1 \
    -P mesh_qa_audit.py -- --import model.glb --profile roblox [--accessory] [--ground 0.0]

Exit codes:
  0: audit executed (ok=True) and passed (pass=True), or --no-fail-on-error set
  1: runtime/script failure (ok=False)
  2: audit executed (ok=True) but failed acceptance gate (pass=False)
"""

import argparse
import json
import math
import os
import sys
import time

import bmesh
import bpy
from mathutils import Vector
from mathutils.bvhtree import BVHTree

PROFILES = ("game", "roblox", "render", "print")
ROBLOX_MAX_TRIS = 20000
ROBLOX_ACCESSORY_MAX_TRIS = 4000

# Severity matrix: (game, roblox, render, print)
GATE = {
    "no_faces":        ("error",   "error",   "error",   "error"),
    "negative_scale":  ("error",   "error",   "error",   "error"),
    "unapplied_scale": ("error",   "error",   "warning", "error"),
    "double_faces":    ("error",   "error",   "warning", "error"),
    "winding":         ("error",   "error",   "warning", "error"),
    "winding_sliver":  ("warning", "error",   "warning", "error"),
    "inside_out":      ("error",   "error",   "error",   "error"),
    "open_boundary":   ("warning", "error",   None,      "error"),
    "non_manifold":    ("error",   "error",   "warning", "error"),
    "loose":           ("warning", "error",   "warning", "error"),
    "zero_area":       ("warning", "error",   "warning", "error"),
    "ngons":           ("warning", "error",   None,      "warning"),
    "tri_budget":      ("error",   "error",   None,      None),
    "no_uv":           ("error",   "error",   "error",   None),
    "no_uv_flat":      ("warning", "error",   None,      None),
    "material_slots":  ("warning", "warning", "warning", None),
    "z_fighting":      ("error",   "error",   "error",   None),
    "floating":        ("error",   "error",   "error",   "error"),
    "gap":             ("warning", "warning", "warning", "error"),
}


def _import_file(path):
    ext = os.path.splitext(path)[1].lower()
    if ext in (".glb", ".gltf"):
        bpy.ops.import_scene.gltf(filepath=path)
    elif ext == ".fbx":
        bpy.ops.import_scene.fbx(filepath=path)
    elif ext == ".obj":
        bpy.ops.wm.obj_import(filepath=path)
    elif ext == ".stl":
        bpy.ops.wm.stl_import(filepath=path)
    else:
        raise ValueError(f"Unsupported import extension: {ext}")


def _samples_image(tree, seen=None):
    if tree is None:
        return False
    seen = seen or set()
    if tree in seen:
        return False
    seen.add(tree)
    for nd in tree.nodes:
        if nd.type == "TEX_IMAGE":
            return True
        if nd.type == "GROUP" and _samples_image(nd.node_tree, seen):
            return True
    return False


def _welded_bmesh(obj, evaluated, weld_dist):
    bm = bmesh.new()
    if evaluated:
        dg = bpy.context.evaluated_depsgraph_get()
        eo = obj.evaluated_get(dg)
        me = eo.to_mesh()
        bm.from_mesh(me)
        eo.to_mesh_clear()
    else:
        bm.from_mesh(obj.data)

    bm.transform(obj.matrix_world)
    if weld_dist > 0 and len(bm.verts) > 0:
        bmesh.ops.remove_doubles(bm, verts=bm.verts[:], dist=weld_dist)

    bm.verts.ensure_lookup_table()
    bm.edges.ensure_lookup_table()
    bm.faces.ensure_lookup_table()
    bm.normal_update()

    # Count duplicate and zero-area faces
    seen_same = set()
    seen_sets = {}
    double_faces = 0
    zero_area = 0
    for f in bm.faces:
        if f.calc_area() < 1e-12:
            zero_area += 1
        v_ids = tuple(v.index for v in f.verts)
        key_set = frozenset(v_ids)
        if key_set in seen_sets:
            double_faces += 1
        else:
            seen_sets[key_set] = v_ids
            seen_same.add(v_ids)
    return bm, double_faces, zero_area


def _boundary_loops(bm):
    edges = {e for e in bm.edges if e.is_boundary}
    loops = []
    while edges:
        start = edges.pop()
        count = 1
        stack = [start]
        while stack:
            e = stack.pop()
            for v in e.verts:
                for n in v.link_edges:
                    if n in edges:
                        edges.remove(n)
                        stack.append(n)
                        count += 1
        loops.append(count)
    return sorted(loops, reverse=True)


def _winding_check(bm, step):
    mixed = 0
    suspects = set()
    for e in bm.edges:
        if len(e.link_faces) != 2:
            continue
        l1, l2 = e.link_loops[0], e.link_loops[1]
        if l1.vert == l2.vert:
            mixed += 1
            suspects.update(e.link_faces)
    if not suspects:
        return 0, []
    bm.faces.index_update()
    tree = BVHTree.FromBMesh(bm)
    inward = []
    for f in suspects:
        n = f.normal
        if n.length < 1e-8:
            continue
        near = {g.index for v in f.verts for g in v.link_faces}
        origin = f.calc_center_median() + n * step
        for _ in range(8):
            loc, hit_n, idx, _d = tree.ray_cast(origin, n)
            if loc is None:
                break
            if idx not in near:
                if hit_n.dot(n) > 0:
                    inward.append(f)
                break
            origin = loc + n * step
    return mixed, inward


def _mesh_islands(bm, det_sign):
    visited = set()
    islands = []
    for f in bm.faces:
        if f.index in visited:
            continue
        comp = []
        stack = [f]
        visited.add(f.index)
        while stack:
            cur = stack.pop()
            comp.append(cur)
            for e in cur.edges:
                for nf in e.link_faces:
                    if nf.index not in visited:
                        visited.add(nf.index)
                        stack.append(nf)
        # Check closedness and signed volume
        comp_edges = {e for cf in comp for e in cf.edges}
        closed = all(not e.is_boundary for e in comp_edges)
        vol = 0.0
        area = 0.0
        coords = []
        vmap = {}
        polys = []
        centers = []
        normals = []
        min_z = float("inf")
        max_z = float("-inf")
        for cf in comp:
            area += cf.calc_area()
            centers.append(cf.calc_center_median())
            normals.append(cf.normal.copy())
            poly = []
            for v in cf.verts:
                if v.index not in vmap:
                    vmap[v.index] = len(coords)
                    coords.append(v.co.copy())
                    if v.co.z < min_z:
                        min_z = v.co.z
                    if v.co.z > max_z:
                        max_z = v.co.z
                poly.append(vmap[v.index])
            polys.append(poly)
            if closed and len(cf.verts) >= 3:
                v0 = cf.verts[0].co
                for i in range(1, len(cf.verts) - 1):
                    v1 = cf.verts[i].co
                    v2 = cf.verts[i + 1].co
                    vol += v0.dot(v1.cross(v2)) / 6.0
        # Extract unique triangle edges and world-space AABB for exact contact / containment tests
        edges_set = set()
        for poly in polys:
            plen = len(poly)
            for k in range(plen):
                a, b = poly[k], poly[(k + 1) % plen]
                if a != b:
                    edges_set.add((a, b) if a < b else (b, a))
        if coords:
            bmin = Vector([min(c[k] for c in coords) for k in range(3)])
            bmax = Vector([max(c[k] for c in coords) for k in range(3)])
        else:
            bmin = Vector((0.0, 0.0, 0.0))
            bmax = Vector((0.0, 0.0, 0.0))
        islands.append({
            "faces": len(comp),
            "area": area,
            "closed": closed,
            "volume": vol * det_sign,
            "coords": coords,
            "polys": polys,
            "edges": list(edges_set),
            "centers": centers,
            "normals": normals,
            "min_z": min_z,
            "max_z": max_z,
            "bbox_min": bmin,
            "bbox_max": bmax,
        })
    return islands


def _aabb_gap(a_min, a_max, b_min, b_max):
    """Exact minimum Euclidean distance between two axis-aligned bounding boxes (0 if overlapping)."""
    dx = max(a_min.x - b_max.x, b_min.x - a_max.x, 0.0)
    dy = max(a_min.y - b_max.y, b_min.y - a_max.y, 0.0)
    dz = max(a_min.z - b_max.z, b_min.z - a_max.z, 0.0)
    return math.sqrt(dx * dx + dy * dy + dz * dz)


def _deterministic_sample_points(coords, centers, max_points=512):
    """Deterministic stratified sampling across vertices + face centers (order-stable and covers >500 verts)."""
    # Sort lexicographically by rounded coordinates so sampling is insensitive to vertex/export order
    pts = sorted(coords, key=lambda v: (round(v.x, 6), round(v.y, 6), round(v.z, 6)))
    n = len(pts)
    if n + len(centers) <= max_points:
        return pts + list(centers)
    budget_verts = max(16, int(max_points * 0.75))
    budget_centers = max(0, max_points - budget_verts)
    out = []
    if n <= budget_verts:
        out.extend(pts)
    else:
        step = n / float(budget_verts)
        for k in range(budget_verts):
            out.append(pts[int(k * step)])
    if centers and budget_centers > 0:
        c_sorted = sorted(centers, key=lambda v: (round(v.x, 6), round(v.y, 6), round(v.z, 6)))
        nc = len(c_sorted)
        if nc <= budget_centers:
            out.extend(c_sorted)
        else:
            step = nc / float(budget_centers)
            for k in range(budget_centers):
                out.append(c_sorted[int(k * step)])
    return out


def _point_inside_closed_bvh(pt, tree):
    """Odd-even ray parity test using multiple deterministic non-degenerate directions."""
    dirs = (
        Vector((1.0, 0.137, 0.219)).normalized(),
        Vector((-0.311, 1.0, 0.173)).normalized(),
        Vector((0.233, -0.191, 1.0)).normalized(),
    )
    inside_votes = 0
    for d in dirs:
        hits = 0
        origin = pt.copy()
        for _ in range(64):
            loc, _nrm, _idx, _dist = tree.ray_cast(origin, d)
            if loc is None:
                break
            hits += 1
            origin = loc + d * 1e-5
        if (hits % 2) == 1:
            inside_votes += 1
    return inside_votes >= 2


def _segment_segment_dist(p1, q1, p2, q2):
    """Exact minimum Euclidean distance between 3D line segments [p1,q1] and [p2,q2]."""
    d1 = q1 - p1
    d2 = q2 - p2
    r = p1 - p2
    a = d1.dot(d1)
    e = d2.dot(d2)
    f = d2.dot(r)
    eps = 1e-12
    if a <= eps and e <= eps:
        return (p1 - p2).length
    if a <= eps:
        s = 0.0
        t = max(0.0, min(1.0, f / e))
    else:
        c = d1.dot(r)
        if e <= eps:
            t = 0.0
            s = max(0.0, min(1.0, -c / a))
        else:
            b = d1.dot(d2)
            denom = a * e - b * b
            if denom != 0.0:
                s = max(0.0, min(1.0, (b * f - c * e) / denom))
            else:
                s = 0.0
            t = (b * s + f) / e
            if t < 0.0:
                t = 0.0
                s = max(0.0, min(1.0, -c / a))
            elif t > 1.0:
                t = 1.0
                s = max(0.0, min(1.0, (b - c) / a))
    cp1 = p1 + d1 * s
    cp2 = p2 + d2 * t
    return (cp1 - cp2).length


def _inflated_bbox_intersects(part_a, part_b, margin):
    return _aabb_gap(part_a["bbox_min"], part_a["bbox_max"], part_b["bbox_min"], part_b["bbox_max"]) <= margin


def _edge_bvh_close(part_a, tree_b, tol, max_edges=512):
    """Check whether any edge of part_a passes within tol of tree_b (via raycast + midpoint sampling)."""
    coords_a = part_a["coords"]
    edges_a = part_a["edges"]
    if not edges_a:
        return False, float("inf")
    if len(edges_a) > max_edges:
        step = len(edges_a) / float(max_edges)
        sampled_edges = [edges_a[int(k * step)] for k in range(max_edges)]
    else:
        sampled_edges = edges_a
    best = float("inf")
    for ia, ib in sampled_edges:
        p0 = coords_a[ia]
        p1 = coords_a[ib]
        vec = p1 - p0
        elen = vec.length
        if elen < 1e-12:
            continue
        # Quick exact segment intersection against tree_b
        loc, _nrm, _idx, dist = tree_b.ray_cast(p0, vec / elen, elen)
        if loc is not None:
            return True, 0.0
        # Check midpoint and quarter points for grazing / coplanar face-to-face contact
        for frac in (0.5, 0.25, 0.75):
            sample = p0 + vec * frac
            _loc, _nrm, _idx, d = tree_b.find_nearest(sample)
            if d is not None:
                if d < best:
                    best = d
                if best <= tol:
                    return True, best
    return False, best


def _edge_pair_close(part_a, part_b, tol, max_edges=256):
    """Check exact shortest edge-to-edge distance for skewed or flush-crossing edges."""
    ca, cb = part_a["coords"], part_b["coords"]
    ea, eb = part_a["edges"], part_b["edges"]
    if not ea or not eb:
        return False, float("inf")
    # Filter edges to those inside the mutually expanded overlap box first
    omin = Vector([max(part_a["bbox_min"][k], part_b["bbox_min"][k]) - tol for k in range(3)])
    omax = Vector([min(part_a["bbox_max"][k], part_b["bbox_max"][k]) + tol for k in range(3)])

    def _filter(coords, edges):
        kept = []
        for ia, ib in edges:
            p, q = coords[ia], coords[ib]
            if (
                max(p.x, q.x) >= omin.x and min(p.x, q.x) <= omax.x
                and max(p.y, q.y) >= omin.y and min(p.y, q.y) <= omax.y
                and max(p.z, q.z) >= omin.z and min(p.z, q.z) <= omax.z
            ):
                kept.append((p, q))
        if len(kept) > max_edges:
            step = len(kept) / float(max_edges)
            kept = [kept[int(k * step)] for k in range(max_edges)]
        return kept

    fa = _filter(ca, ea)
    fb = _filter(cb, eb)
    if not fa or not fb:
        return False, float("inf")
    best = float("inf")
    for p1, q1 in fa:
        for p2, q2 in fb:
            # Fast per-pair AABB skip
            if (
                max(p1.x, q1.x) + tol < min(p2.x, q2.x)
                or max(p2.x, q2.x) + tol < min(p1.x, q1.x)
                or max(p1.y, q1.y) + tol < min(p2.y, q2.y)
                or max(p2.y, q2.y) + tol < min(p1.y, q1.y)
                or max(p1.z, q1.z) + tol < min(p2.z, q2.z)
                or max(p2.z, q2.z) + tol < min(p1.z, q1.z)
            ):
                continue
            d = _segment_segment_dist(p1, q1, p2, q2)
            if d < best:
                best = d
                if best <= tol:
                    return True, best
    return False, best


def _pair_contact_classification(part_a, part_b, tree_a, tree_b, tol, *, sample_limit=512):
    """Classify relationship between two mesh islands symmetrically.

    Returns (relation, distance) where relation is one of:
      'intersecting' | 'touching' | 'contained' | 'separated'
    """
    box_gap = _aabb_gap(part_a["bbox_min"], part_a["bbox_max"], part_b["bbox_min"], part_b["bbox_max"])
    if box_gap > tol:
        # Still check bidirectional vertices? No: exact Euclidean surface distance >= AABB gap.
        return "separated", box_gap

    # 1. Exact BVH triangle-triangle intersection
    if tree_a.overlap(tree_b):
        return "intersecting", 0.0

    # 2. Bidirectional deterministic stratified vertex/face-center -> BVH nearest surface distance
    best = float("inf")
    pts_a = _deterministic_sample_points(part_a["coords"], part_a["centers"], max_points=sample_limit)
    for pt in pts_a:
        _loc, _n, _idx, d = tree_b.find_nearest(pt)
        if d is not None and d < best:
            best = d
            if best <= tol:
                return "touching", best

    pts_b = _deterministic_sample_points(part_b["coords"], part_b["centers"], max_points=sample_limit)
    for pt in pts_b:
        _loc, _n, _idx, d = tree_a.find_nearest(pt)
        if d is not None and d < best:
            best = d
            if best <= tol:
                return "touching", best

    # 3. Exact edge-BVH ray/midpoint contact (catches flush face-to-face crosses whose corners sit outside)
    hit_ab, d_ab = _edge_bvh_close(part_a, tree_b, tol)
    if d_ab < best:
        best = d_ab
    if hit_ab:
        return "touching", best

    hit_ba, d_ba = _edge_bvh_close(part_b, tree_a, tol)
    if d_ba < best:
        best = d_ba
    if hit_ba:
        return "touching", best

    # 4. Exact edge-to-edge minimum distance (catches flush perpendicular edges crossing in mid-span)
    hit_ee, d_ee = _edge_pair_close(part_a, part_b, tol)
    if d_ee < best:
        best = d_ee
    if hit_ee:
        return "touching", best

    # 5. Full containment check (closed shell completely enclosing a smaller island)
    if part_a["closed"] and part_a["coords"] and part_b["coords"]:
        if (
            part_b["bbox_min"].x >= part_a["bbox_min"].x - tol
            and part_b["bbox_max"].x <= part_a["bbox_max"].x + tol
            and part_b["bbox_min"].y >= part_a["bbox_min"].y - tol
            and part_b["bbox_max"].y <= part_a["bbox_max"].y + tol
            and part_b["bbox_min"].z >= part_a["bbox_min"].z - tol
            and part_b["bbox_max"].z <= part_a["bbox_max"].z + tol
        ):
            probe = part_b["centers"][0] if part_b["centers"] else part_b["coords"][0]
            if _point_inside_closed_bvh(probe, tree_a):
                return "contained", 0.0
    if part_b["closed"] and part_a["coords"] and part_b["coords"]:
        if (
            part_a["bbox_min"].x >= part_b["bbox_min"].x - tol
            and part_a["bbox_max"].x <= part_b["bbox_max"].x + tol
            and part_a["bbox_min"].y >= part_b["bbox_min"].y - tol
            and part_a["bbox_max"].y <= part_b["bbox_max"].y + tol
            and part_a["bbox_min"].z >= part_b["bbox_min"].z - tol
            and part_a["bbox_max"].z <= part_b["bbox_max"].z + tol
        ):
            probe = part_a["centers"][0] if part_a["centers"] else part_a["coords"][0]
            if _point_inside_closed_bvh(probe, tree_b):
                return "contained", 0.0

    # Fall back to exact lower bound when AABB overlaps without touching
    if not math.isfinite(best):
        best = box_gap
    return "separated", best


def audit_deliverable(
    objs,
    profile="game",
    evaluated=True,
    ground=None,
    max_tris=None,
    accessory=False,
    max_tris_proximity=150000,
    proximity_budget_sec=20.0,
):
    if profile not in PROFILES:
        raise ValueError(f"profile must be one of {PROFILES}")
    col = PROFILES.index(profile)
    meshes = [o for o in objs if o.type == "MESH"]
    if not meshes:
        raise ValueError("No mesh objects selected for audit")

    bpy.context.view_layer.update()
    boxes = {o.name: [o.matrix_world @ Vector(c) for c in o.bound_box] for o in meshes}
    all_pts = [p for pts in boxes.values() for p in pts]
    diag = (
        Vector([max(p[k] for p in all_pts) for k in range(3)])
        - Vector([min(p[k] for p in all_pts) for k in range(3)])
    ).length or 1.0

    eps = diag * 1e-4
    tol = diag * 2e-3
    gap = diag * 1e-2
    weld = diag * 1e-6

    tri_cap = max_tris
    if tri_cap is None and profile == "roblox":
        tri_cap = ROBLOX_ACCESSORY_MAX_TRIS if accessory else ROBLOX_MAX_TRIS

    report = {
        "ok": True,
        "pass": True,
        "profile": profile,
        "diagonal": round(diag, 5),
        "errors": [],
        "warnings": [],
        "skipped": [],
        "per_object": {},
    }

    def flag(check, names, msg):
        level = GATE[check][col]
        if level is None:
            return
        bucket = "errors" if level == "error" else "warnings"
        report[bucket].append(msg)
        for n in names:
            if n in report["per_object"]:
                report["per_object"][n][bucket].append(msg)

    parts = []
    owners = []
    total_tris = 0

    for o in meshes:
        n = o.name
        lo = Vector([min(p[k] for p in boxes[n]) for k in range(3)])
        hi = Vector([max(p[k] for p in boxes[n]) for k in range(3)])
        dims = [round(hi[k] - lo[k], 4) for k in range(3)]
        report["per_object"][n] = {
            "tris": 0,
            "islands": 0,
            "dimensions": dims,
            "errors": [],
            "warnings": [],
        }

        bm, double_faces, zero_area = _welded_bmesh(o, evaluated, weld)
        if len(bm.faces) == 0:
            flag("no_faces", [n], f"{n}: no faces after modifiers")
            bm.free()
            continue

        det = o.matrix_world.determinant()
        scale = o.matrix_world.to_scale()
        if det < 0:
            flag("negative_scale", [n], f"{n}: negative scale (mirrored); apply scale and recalculate normals")
        elif any(abs(s - 1.0) > 1e-3 for s in scale):
            flag("unapplied_scale", [n], f"{n}: unapplied scale {[round(s, 3) for s in scale]}")

        isl = _mesh_islands(bm, 1.0 if det >= 0 else -1.0)
        tris = sum(len(f.verts) - 2 for f in bm.faces)
        total_tris += tris
        report["per_object"][n]["tris"] = tris
        report["per_object"][n]["islands"] = len(isl)

        if double_faces:
            flag("double_faces", [n], f"{n}: {double_faces} duplicate/back-to-back faces")

        mixed, inward = _winding_check(bm, eps)
        if inward:
            total_area = max(sum(f.calc_area() for f in bm.faces), 1e-12)
            share = sum(f.calc_area() for f in inward) / total_area
            msg = f"{n}: {len(inward)} faces pointing inward ({share:.2%} of surface)"
            flag("winding" if share >= 1e-3 else "winding_sliver", [n], msg)
        elif mixed:
            report["warnings"].append(f"{n}: {mixed} opposite-winding fold edges; inspect with backface culling")
        else:
            inv = sum(1 for p in isl if p["closed"] and p["volume"] < -(diag ** 3) * 1e-9)
            if inv:
                flag("inside_out", [n], f"{n}: {inv} closed part(s) with normals pointing inward")

        holes = _boundary_loops(bm)
        if holes:
            flag("open_boundary", [n], f"{n}: {len(holes)} open boundary loop(s) ({sum(holes)} edges)")

        nm = sum(1 for e in bm.edges if len(e.link_faces) > 2)
        if nm:
            flag("non_manifold", [n], f"{n}: {nm} non-manifold edge(s)")

        loose = sum(1 for v in bm.verts if not v.link_edges) + sum(1 for e in bm.edges if not e.link_faces)
        if loose:
            flag("loose", [n], f"{n}: {loose} loose vertices or edges")

        if zero_area:
            flag("zero_area", [n], f"{n}: {zero_area} zero-area face(s)")

        ngons = sum(1 for f in bm.faces if len(f.verts) > 4)
        if ngons:
            flag("ngons", [n], f"{n}: {ngons} n-gon face(s)")

        if tri_cap is not None and tris > tri_cap:
            flag("tri_budget", [n], f"{n}: {tris} tris exceeds cap of {tri_cap}")

        eval_obj = o.evaluated_get(bpy.context.evaluated_depsgraph_get()) if evaluated else o
        mats = [s.material for s in eval_obj.material_slots]
        if not bm.loops.layers.uv:
            textured = any(m and _samples_image(m.node_tree) for m in mats)
            flag("no_uv" if textured else "no_uv_flat", [n], f"{n}: missing UV map")
        if not mats or None in mats:
            flag("material_slots", [n], f"{n}: missing material or empty material slot")

        bm.free()
        parts.extend(isl)
        owners.extend([n] * len(isl))

    # Proximity checks: z-fighting and floating islands
    if total_tris > max_tris_proximity:
        report["skipped"].append(
            f"proximity checks skipped: total_tris ({total_tris}) > limit ({max_tris_proximity})"
        )
    elif len(parts) > 1:
        coords, polys, face_part = [], [], []
        for idx, p in enumerate(parts):
            offset = len(coords)
            polys.extend([[k + offset for k in poly] for poly in p["polys"]])
            coords.extend(p["coords"])
            face_part.extend([idx] * p["faces"])

        tree = BVHTree.FromPolygons(coords, polys)
        zf_hits = {}
        for i, p in enumerate(parts):
            for c, nrm in zip(p["centers"], p["normals"]):
                for loc, hn, fidx, _dist in tree.find_nearest_range(c, eps):
                    j = face_part[fidx]
                    if j == i:
                        continue
                    if nrm.dot(hn) > 0.999:
                        off = c - loc
                        if (off - off.dot(hn) * hn).length < eps * 0.01:
                            key = (min(owners[i], owners[j]), max(owners[i], owners[j]))
                            zf_hits[key] = zf_hits.get(key, 0) + 1
        for (a, b), count in sorted(zf_hits.items()):
            label = f"{a} (self)" if a == b else f"{a} <-> {b}"
            flag("z_fighting", {a, b}, f"{label}: {count} coplanar overlapping faces (z-fighting)")

        # Union-find connected components by surface proximity
        parent = list(range(len(parts)))

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def union(a, b):
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[ra] = rb

        part_trees = [BVHTree.FromPolygons(p["coords"], p["polys"]) for p in parts]
        min_dist = {}
        contact_relations = {"intersecting": 0, "touching": 0, "contained": 0, "separated": 0}
        proximity_deadline = time.monotonic() + max(0.5, float(proximity_budget_sec))
        proximity_start = time.monotonic()
        proximity_timed_out = False
        for i in range(len(parts)):
            if proximity_timed_out:
                break
            for j in range(i + 1, len(parts)):
                if time.monotonic() >= proximity_deadline:
                    proximity_timed_out = True
                    report["skipped"].append(
                        f"proximity check exceeded budget ({proximity_budget_sec:.1f}s) at pair ({i}, {j}) of {len(parts)} islands"
                    )
                    report["status"] = "undetermined"
                    break
                relation, dist = _pair_contact_classification(
                    parts[i], parts[j], part_trees[i], part_trees[j], tol
                )
                contact_relations[relation] += 1
                if relation in ("intersecting", "touching", "contained"):
                    union(i, j)
                else:
                    min_dist[(i, j)] = dist
        report["contact_relations"] = contact_relations
        report["proximity_elapsed_ms"] = round((time.monotonic() - proximity_start) * 1000.0, 2)

        if not proximity_timed_out:
            # Anchor group: parts on ground if specified, else largest surface area component
            if ground is not None:
                grounded = [i for i, p in enumerate(parts) if p["min_z"] <= ground + tol and p["max_z"] >= ground - tol]
                for k in range(1, len(grounded)):
                    union(grounded[0], grounded[k])
                anchor_root = find(grounded[0]) if grounded else None
            else:
                anchor_root = None

            if anchor_root is None:
                comp_area = {}
                for i, p in enumerate(parts):
                    r = find(i)
                    comp_area[r] = comp_area.get(r, 0.0) + p["area"]
                anchor_root = max(comp_area, key=comp_area.get)

            checked_roots = set()
            for i in range(len(parts)):
                r = find(i)
                if r == anchor_root or r in checked_roots:
                    continue
                checked_roots.add(r)
                # Shortest distance to anchor component
                best = float("inf")
                for a in range(len(parts)):
                    if find(a) != r:
                        continue
                    for b in range(len(parts)):
                        if find(b) != anchor_root:
                            continue
                        d = min_dist.get((min(a, b), max(a, b)), float("inf"))
                        if d < best:
                            best = d
                if best > gap:
                    flag("floating", [owners[i]], f"{owners[i]}: floating part/fragment ({best:.4f} units from main asset)")
                elif best > tol:
                    flag("gap", [owners[i]], f"{owners[i]}: gap of {best:.4f} units from main asset")

    report["total_tris"] = total_tris
    report["pass"] = len(report["errors"]) == 0 and len(report["skipped"]) == 0
    return report


def main():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    parser = argparse.ArgumentParser(description="Headless Blender 3D QA Gate")
    parser.add_argument("--import", dest="import_path", help="Optional GLB/FBX/OBJ/STL file to import first")
    parser.add_argument("--objects", nargs="*", help="Specific mesh object names to audit (default: all meshes)")
    parser.add_argument("--profile", choices=PROFILES, default="game", help="QA rule profile")
    parser.add_argument("--accessory", action="store_true", help="Apply Roblox 4,000-tri accessory budget")
    parser.add_argument("--max-tris", type=int, default=None, help="Override per-mesh triangle budget")
    parser.add_argument("--ground", type=float, default=None, help="Ground plane Z height for floor-resting assemblies")
    parser.add_argument("--no-modifiers", action="store_true", help="Audit raw mesh data without modifiers")
    parser.add_argument("--json", dest="json_out", help="Optional path to write JSON report")
    parser.add_argument("--no-fail-on-error", action="store_true", help="Exit 0 even if pass=False")
    args = parser.parse_args(argv)

    if args.import_path:
        bpy.ops.wm.read_factory_settings(use_empty=True)
        _import_file(args.import_path)

    if args.objects:
        missing = [name for name in args.objects if name not in bpy.data.objects]
        if missing:
            raise ValueError(f"Objects not found in scene: {missing}")
        objs = [bpy.data.objects[name] for name in args.objects]
    else:
        objs = [o for o in bpy.data.objects if o.type == "MESH"]

    result = audit_deliverable(
        objs,
        profile=args.profile,
        evaluated=not args.no_modifiers,
        ground=args.ground,
        max_tris=args.max_tris,
        accessory=args.accessory,
    )

    payload = json.dumps(result, indent=2)
    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as f:
            f.write(payload)
    print(payload)

    if not result["pass"] and not args.no_fail_on_error:
        sys.exit(2)


if __name__ == "__main__":
    main()
