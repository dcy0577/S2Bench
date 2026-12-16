"""Register each scene's reference model (IFC / CityGML) to its prepared point cloud.

    python register.py cras_lab | livingbim | tum_facade | dekh | bimnet  [--scene S]

Convention (every scene with a reference model): gt/reference_to_cloud.json holds the 4x4 matrix that maps
reference-model coordinates (metres, as ifcopenshell / the CityGML file give them) to input/cloud.laz
coordinates, and gt/reference_aligned.{ifc,gml} is the model rewritten in the cloud frame.

* dekh, bimnet: the dataset's own alignment is used (matrix = -local offset); ICP is run only to report how far
  a free fit would move it ("published", never overwritten).
* tum_facade: start from SHIFT.txt (same EPSG:25832 XY), z from a 1-D height correlation, then ICP.
* cras_lab, livingbim: unknown frame. Yaw candidates from the dominant wall direction (x 4 quadrants), XY from a
  2-D correlation of wall/door/window plan maps, z from a correlation of horizontal-surface heights that keeps the
  facing apart (scanned floor <-> up-facing model faces, scanned ceiling <-> down-facing ones: a slab's underside
  must not take the floor); every candidate is refined by ICP and the best inlier score wins (margin to the
  runner-up is reported). ICP and the inlier score match floor/ceiling points only to faces of their facing.
ICP: trimmed point-to-plane, 4 DoF (yaw + translation, gravity-aligned scans), on structural classes only.
Metrics: point-to-plane distance of structural points to the model surface (nearest sample within 0.5 m);
"horizontal" = floor and ceiling points against faces of their facing only, with the signed height offset.
Outputs also gt/alignment_overlay.png (plan + elevation) for visual checking.
"""
import argparse
import glob
import json
import os
import re
import sys
import time
import xml.etree.ElementTree as ET

import laspy
import numpy as np
from scipy.signal import fftconvolve
from scipy.spatial import cKDTree

DEFAULT_ROOT = os.environ.get("SCAN2BIM_DATA") or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
RNG = np.random.default_rng(0)
STRUCT = {"wall", "floor", "ceiling", "door", "window", "column", "beam", "slab", "stair", "stairs", "railing", "roof"}
FACING = {"floor": 1, "ceiling": -1}   # scanned from inside: floors face up, ceilings down (model normals point out)
IFC_TYPES = ("IfcWall", "IfcSlab", "IfcCovering", "IfcColumn", "IfcBeam", "IfcDoor", "IfcWindow", "IfcCurtainWall",
             "IfcPlate", "IfcMember", "IfcStair", "IfcStairFlight", "IfcRailing", "IfcRoof", "IfcRamp")


# ---------------------------------------------------------------- reference surface samples
def sample_triangles(a, b, c, spacing):
    cr = np.cross(b - a, c - a)
    area = 0.5 * np.linalg.norm(cr, axis=1)
    ok = area > 1e-8
    a, b, c, cr, area = a[ok], b[ok], c[ok], cr[ok], area[ok]
    n = cr / (2 * area[:, None])
    k = np.maximum(1, np.ceil(area / spacing ** 2).astype(np.int64))
    idx = np.repeat(np.arange(len(a)), k)
    u = RNG.random((len(idx), 2))
    flip = u.sum(1) > 1
    u[flip] = 1 - u[flip]
    p = a[idx] + u[:, :1] * (b - a)[idx] + u[:, 1:] * (c - a)[idx]
    return p, n[idx], idx, ok


def ifc_samples(path, spacing):
    import ifcopenshell
    import ifcopenshell.geom
    f = ifcopenshell.open(path)
    s = ifcopenshell.geom.settings()
    s.set("use-world-coords", True)
    els = [e for t in IFC_TYPES for e in f.by_type(t)]
    P, N, C = [], [], []
    if els:
        it = ifcopenshell.geom.iterator(s, f, include=els)
        if it.initialize():
            while True:
                sh = it.get()
                v = np.array(sh.geometry.verts, dtype=np.float64).reshape(-1, 3)
                t = np.array(sh.geometry.faces, dtype=np.int64).reshape(-1, 3)
                if len(t):
                    p, n, _, _ = sample_triangles(v[t[:, 0]], v[t[:, 1]], v[t[:, 2]], spacing)
                    P.append(p); N.append(n); C += [f.by_id(sh.id).is_a()] * len(p)
                if not it.next():
                    break
    return np.concatenate(P), np.concatenate(N), np.array(C)


def gml_polygons(path):
    """Yield (semantic class, exterior ring (n,3), [interior rings]) for every gml:Polygon."""
    sem_tags = {"WallSurface", "RoofSurface", "GroundSurface", "ClosureSurface", "OuterCeilingSurface",
                "OuterFloorSurface", "Window", "Door", "BuildingInstallation"}
    stack = []
    for ev, el in ET.iterparse(path, events=("start", "end")):
        tag = el.tag.rsplit("}", 1)[-1]
        if ev == "start":
            stack.append(tag)
            continue
        stack.pop()
        if tag == "Polygon":
            sem = next((t for t in reversed(stack) if t in sem_tags), "Other")
            rings = []
            for ring_tag in ("exterior", "interior"):
                for r in el.iter():
                    if r.tag.rsplit("}", 1)[-1] != ring_tag:
                        continue
                    pl = [x for x in r.iter() if x.tag.rsplit("}", 1)[-1] == "posList"]
                    if pl:
                        xyz = np.array(pl[0].text.split(), dtype=np.float64).reshape(-1, 3)
                    else:
                        xyz = np.array([x.text.split() for x in r.iter() if x.tag.rsplit("}", 1)[-1] == "pos"],
                                       dtype=np.float64)
                    rings.append((ring_tag, xyz))
            ext = [x for t, x in rings if t == "exterior"]
            if ext and len(ext[0]) >= 3:
                yield sem, ext[0], [x for t, x in rings if t == "interior"]
            el.clear()


def gml_samples(path, spacing, offset=None):
    import shapely
    from shapely.geometry import Polygon
    A, B, Cc, S = [], [], [], []
    for sem, ext, holes in gml_polygons(path):
        if offset is not None:
            ext = ext - offset
            holes = [h - offset for h in holes]
        o = ext.mean(0)
        _, _, vt = np.linalg.svd(ext - o, full_matrices=False)
        e1, e2 = vt[0], vt[1]
        to2 = lambda x: np.stack([(x - o) @ e1, (x - o) @ e2], 1)  # noqa: E731
        try:
            poly = Polygon(to2(ext), [to2(h) for h in holes if len(h) >= 3])
            if not poly.is_valid:
                poly = poly.buffer(0)
            tris = shapely.get_parts(shapely.constrained_delaunay_triangles(poly))
        except Exception:  # noqa: BLE001 -- degenerate ring
            continue
        for tri in tris:
            q = np.array(tri.exterior.coords)[:3]
            q3 = o + q[:, :1] * e1 + q[:, 1:] * e2
            A.append(q3[0]); B.append(q3[1]); Cc.append(q3[2]); S.append(sem)
    a, b, c = np.array(A), np.array(B), np.array(Cc)
    p, n, idx, ok = sample_triangles(a, b, c, spacing)
    return p, n, np.array(S)[ok][idx]


# ---------------------------------------------------------------- cloud
def load_cloud(scene_dir):
    m = json.load(open(os.path.join(scene_dir, "scene.json"), encoding="utf-8"))
    las = laspy.read(os.path.join(scene_dir, "input", "cloud.laz"))
    xyz = np.stack([las.x, las.y, las.z], axis=1)
    lab = np.load(os.path.join(scene_dir, "gt", "labels_sem.npy"))
    names = {int(k): v.lower() for k, v in m["labels"].items()}
    cls = np.array([names.get(int(i), "") for i in range(lab.max() + 1)])[lab]
    return m, xyz, cls


def voxel_sub(x, v):
    k = np.floor(x / v).astype(np.int64)
    _, i = np.unique(k[:, 0] * 73856093 ^ k[:, 1] * 19349663 ^ k[:, 2] * 83492791, return_index=True)
    return i


def normals(x, k=16):
    _, nn = cKDTree(x).query(x, k=k)
    P = x[nn] - x[nn].mean(1, keepdims=True)
    w, v = np.linalg.eigh(np.einsum("nki,nkj->nij", P, P))
    return v[:, :, 0]


# ---------------------------------------------------------------- coarse search
def dominant_yaw(n, w=None):
    """Dominant horizontal normal direction modulo 90 deg (radians)."""
    m = np.abs(n[:, 2]) < 0.3
    ang = np.mod(np.arctan2(n[m, 1], n[m, 0]), np.pi / 2)
    h, e = np.histogram(ang, bins=180, range=(0, np.pi / 2))
    h = h + np.roll(h, 1) + np.roll(h, -1)
    i = int(np.argmax(h))
    c = (e[i] + e[i + 1]) / 2
    d = np.angle(np.exp(4j * (ang - c)))  # wrapped residual (x4 = mod 90)
    sel = np.abs(d) < np.radians(4)
    return c + np.mean(d[sel]) / 4 if sel.any() else c


def rotz(t):
    c, s = np.cos(t), np.sin(t)
    return np.array([[c, -s, 0], [s, c, 0], [0, 0, 1.0]])


def facing_of(cls):
    """+1 up-facing (floor), -1 down-facing (ceiling), 0 other, per cloud point."""
    return np.array([FACING.get(c, 0) for c in cls], dtype=np.int8) if len(cls) else np.zeros(0, np.int8)


def z_shift(pairs, cell=0.02):
    """dz maximising the summed overlap of height histograms over (model z, cloud z) channels.

    Each channel is normalised to its own peak, so a model without ceilings still aligns its floor and a large
    floor cannot outvote the ceiling channel."""
    pairs = [(a, b) for a, b in pairs if len(a) > 100 and len(b) > 100]
    if not pairs:
        return 0.0
    lo = min(min(a.min(), b.min()) for a, b in pairs) - 1
    n = int(np.ceil((max(max(a.max(), b.max()) for a, b in pairs) + 1 - lo) / cell)) + 1
    tot = 0.0
    for a, b in pairs:
        ga = np.log1p(np.histogram(a, bins=n, range=(lo, lo + n * cell))[0])
        gb = np.log1p(np.histogram(b, bins=n, range=(lo, lo + n * cell))[0])
        c = fftconvolve(ga, gb[::-1], mode="full")
        tot = tot + c / c.max()
    return float((int(np.argmax(tot)) - (n - 1)) * cell)


def corr_shift(a_pts, b_pts, cell, w_a=None, w_b=None, dims=(0, 1)):
    """Shift s (len(dims)) maximising overlap of histograms of b + s with a."""
    lo = np.minimum(a_pts[:, dims].min(0), b_pts[:, dims].min(0)) - 1
    hi = np.maximum(a_pts[:, dims].max(0), b_pts[:, dims].max(0)) + 1
    shape = np.ceil((hi - lo) / cell).astype(int) + 1
    def grid(p, w):
        g, _ = np.histogramdd(p[:, dims], bins=shape, range=list(zip(lo, lo + shape * cell)), weights=w)
        return np.log1p(g)
    ga, gb = grid(a_pts, w_a), grid(b_pts, w_b)
    c = fftconvolve(ga, gb[tuple(slice(None, None, -1) for _ in dims)], mode="full")
    i = np.array(np.unravel_index(np.argmax(c), c.shape))
    return (i - (np.array(gb.shape) - 1)) * cell, float(c.max())


# ---------------------------------------------------------------- ICP
def facing_trees(tree, mn):
    """{+1: (tree of up-facing model samples, their indices), -1: (down-facing ...)}."""
    out = {}
    for s in (1, -1):
        idx = np.flatnonzero(mn[:, 2] * s > 0.5)
        out[s] = (cKDTree(tree.data[idx]) if len(idx) else None, idx)
    return out


def nearest(p, tree, mn, dmax, facing=None, sub=None):
    """Nearest model sample within dmax (distance, index into the model arrays; len(mn) = none). Points with
    facing +1 / -1 only see model samples facing the same way (normal z > 0.5 / < -0.5)."""
    d, j = tree.query(p, distance_upper_bound=dmax)
    if facing is None or not facing.any():
        return d, j
    for s, (st, idx) in (sub or facing_trees(tree, mn)).items():
        m = facing == s
        if not m.any():
            continue
        if st is None:
            d[m], j[m] = np.inf, len(mn)
            continue
        dd, jj = st.query(p[m], distance_upper_bound=dmax)
        ok = np.isfinite(dd)
        d[m], j[m] = dd, np.where(ok, idx[np.minimum(jj, len(idx) - 1)], len(mn))
    return d, j


def icp(src, tree, mp, mn, T, stages=(1.0, 0.5, 0.25, 0.12, 0.06), iters=12, freeze_z=False, facing=None):
    """Trimmed point-to-plane ICP, 4 DoF; src (n,3) cloud points, model samples mp/mn; T maps cloud -> model."""
    T = T.copy()
    sub = facing_trees(tree, mn) if facing is not None and facing.any() else None
    for dmax in stages:
        for _ in range(iters):
            p = src @ T[:3, :3].T + T[:3, 3]
            d, j = nearest(p, tree, mn, dmax, facing, sub)
            ok = np.isfinite(d)
            if ok.sum() < 50:
                break
            q, n, pp = mp[j[ok]], mn[j[ok]], p[ok]
            c = pp.mean(0)
            r = np.einsum("ij,ij->i", pp - q, n)
            rel = pp - c
            J = np.stack([n[:, 0] * -rel[:, 1] + n[:, 1] * rel[:, 0], n[:, 0], n[:, 1], n[:, 2]], 1)
            s = 1.4826 * np.median(np.abs(r)) + 1e-4
            w = 1 / np.maximum(1, np.abs(r) / (1.5 * s))          # Huber
            if freeze_z:
                J = J[:, :3]
            x = np.linalg.lstsq(J * w[:, None], -r * w, rcond=None)[0]
            th, t = x[0], np.r_[x[1:3], 0.0 if freeze_z else x[3]]
            D = np.eye(4)
            D[:3, :3] = rotz(th)
            D[:3, 3] = c - rotz(th) @ c + t
            T = D @ T
            if abs(th) < 1e-6 and np.linalg.norm(t) < 1e-5:
                break
    return T


def score(src, tree, mn, T, dmax=0.5, facing=None):
    p = src @ T[:3, :3].T + T[:3, 3]
    d, j = nearest(p, tree, mn, dmax, facing)
    ok = np.isfinite(d)
    r = np.full(len(p), np.inf)
    r[ok] = np.abs(np.einsum("ij,ij->i", p[ok] - tree.data[j[ok]], mn[j[ok]]))
    return r


def horizontal_check(x, cls, tree, mn):
    """Floor / ceiling points against model faces of their own facing (x already in the model's frame): stats
    within 0.5 m as in stats(), plus dz_cm = median cloud z - model z over same-facing faces within 1 m."""
    face = facing_of(cls)
    out = {}
    for name, s in (("floor", 1), ("ceiling", -1)):
        m = face == s
        if m.sum() < 200:
            continue
        p = x[m]
        d, j = nearest(p, tree, mn, 1.0, face[m])
        near = d <= 0.5
        r = np.full(len(p), np.inf)
        r[near] = np.abs(np.einsum("ij,ij->i", p[near] - tree.data[j[near]], mn[j[near]]))
        st = stats(r)
        ok = np.isfinite(d)
        st["dz_cm"] = round(float(np.median(p[ok, 2] - tree.data[j[ok], 2])) * 100, 2) if ok.any() else None
        st["has_face_within_1m"] = round(float(ok.mean()), 3)
        out[name] = st
    return out


def horizontal_problems(h):
    """Why floor / ceiling disagree with the model (empty list = they agree). Floor: median <= 2 cm and >= 80 %
    within 5 cm on up-facing faces. Ceiling: where >= half of it has a down-facing face within 50 cm (models
    without ceilings are allowed), median <= 5 cm."""
    bad = []
    f, c = h.get("floor"), h.get("ceiling")
    if f and (f["median_cm"] is None or f["median_cm"] > 2 or f["within_5cm"] < 0.8):
        bad.append(f"floor disagrees (median {f['median_cm']} cm, within 5 cm {f['within_5cm']:.0%}, "
                   f"height offset {f['dz_cm']} cm)")
    if c and c["matched_within_50cm"] >= 0.5 and (c["median_cm"] is None or c["median_cm"] > 5):
        bad.append(f"ceiling disagrees (median {c['median_cm']} cm, within 5 cm {c['within_5cm']:.0%}, "
                   f"height offset {c['dz_cm']} cm)")
    return bad


def stats(r):
    f = np.isfinite(r)
    return {"n": int(len(r)), "matched_within_50cm": round(float(f.mean()), 3),
            "median_cm": round(float(np.median(r[f])) * 100, 2) if f.any() else None,
            "p90_cm": round(float(np.percentile(r[f], 90)) * 100, 2) if f.any() else None,
            "within_2cm": round(float(np.mean(r < .02)), 3), "within_5cm": round(float(np.mean(r < .05)), 3),
            "within_10cm": round(float(np.mean(r < .10)), 3)}


# ---------------------------------------------------------------- writers
def write_ifc_aligned(src, dst, T):
    import ifcopenshell
    import ifcopenshell.util.placement as up
    import ifcopenshell.util.unit as uu
    f = ifcopenshell.open(src)
    sc = uu.calculate_unit_scale(f)                                   # file length unit -> metre
    roots = [lp for lp in f.by_type("IfcLocalPlacement") if lp.PlacementRelTo is None]
    for lp in roots:
        M = np.array(up.get_axis2placement(lp.RelativePlacement), dtype=np.float64)
        M[:3, 3] *= sc
        M2 = T @ M
        M2[:3, 3] /= sc
        lp.RelativePlacement = f.createIfcAxis2Placement3D(
            f.createIfcCartesianPoint([float(v) for v in M2[:3, 3]]),
            f.createIfcDirection([float(v) for v in M2[:3, 2]]), f.createIfcDirection([float(v) for v in M2[:3, 0]]))
    f.write(dst)
    return len(roots)


def write_gml_aligned(src, dst, T):
    txt = open(src, encoding="utf-8").read()
    def tf(m):
        v = np.array(m.group(2).split(), dtype=np.float64)
        if len(v) % 3:
            return m.group(0)
        v = v.reshape(-1, 3) @ T[:3, :3].T + T[:3, 3]
        return m.group(1) + " ".join(f"{x:.4f}" for x in v.ravel()) + m.group(3)
    txt = re.sub(r"(<gml:(?:posList|pos|lowerCorner|upperCorner)\b[^>]*>)([^<]+)(</gml:)", tf, txt)
    txt = txt.replace('srsName="EPSG:25832"', 'srsName="local (scene cloud frame)"')
    open(dst, "w", encoding="utf-8").write(txt)


def overlay(png, cloud, model, title):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    c = cloud[RNG.choice(len(cloud), min(len(cloud), 150000), replace=False)]
    m = model[RNG.choice(len(model), min(len(model), 150000), replace=False)]
    fig, ax = plt.subplots(1, 2, figsize=(16, 7.5), gridspec_kw={"width_ratios": [1.2, 1]})
    for a, (i, j, lab) in zip(ax, [(0, 1, "plan (x, y)"), (0, 2, "elevation (x, z)")]):
        a.scatter(m[:, i], m[:, j], s=0.15, c="#d62728", alpha=.5, lw=0, label="reference model")
        a.scatter(c[:, i], c[:, j], s=0.15, c="#1f3b73", alpha=.35, lw=0, label="point cloud (structural)")
        a.set_aspect("equal"); a.set_title(lab); a.grid(alpha=.3)
    ax[0].legend(markerscale=30, loc="upper right")
    fig.suptitle(title)
    fig.tight_layout()
    fig.savefig(png, dpi=110)
    plt.close(fig)


# ---------------------------------------------------------------- driver
def register_scene(root, dataset, scene_dir, mode):
    t0 = time.time()
    m, xyz, cls = load_cloud(scene_dir)
    scene = m["scene"]
    offset = np.array(m["frame"]["local = raw - offset"])
    gt = os.path.join(scene_dir, "gt")
    ref = next(iter(glob.glob(os.path.join(gt, "reference.*"))), None)
    if ref is None:
        print(f"  {scene}: no reference model, skipped"); return None
    is_gml = ref.endswith(".gml")
    struct = np.isin(cls, list(STRUCT))
    sx, scl = xyz[struct], cls[struct]
    sub = voxel_sub(sx, 0.05)
    sx, scl = sx[sub], scl[sub]
    if len(sx) > 600_000:
        k = RNG.choice(len(sx), 600_000, replace=False); sx, scl = sx[k], scl[k]
    sn = normals(sx)

    # reference samples, expressed in an initial frame close to the cloud
    T_init = np.eye(4)
    if mode in ("published", "tum"):
        T_init[:3, 3] = -offset                                     # raw frame -> cloud local frame
    if is_gml:
        mp, mn, mc = gml_samples(ref, 0.05)
    else:
        mp, mn, mc = ifc_samples(ref, 0.05)
    mp = mp @ T_init[:3, :3].T + T_init[:3, 3]
    if mode == "tum":   # keep the model near the scanned facades
        lo, hi = sx.min(0) - 5, sx.max(0) + 5
        keep = np.all((mp[:, :2] >= lo[:2]) & (mp[:, :2] <= hi[:2]), axis=1)
        mp, mn, mc = mp[keep], mn[keep], mc[keep]
    tree = cKDTree(mp)
    ii = RNG.choice(len(sx), min(len(sx), 150_000), replace=False)
    icp_src = sx[ii]
    sface = facing_of(scl)
    icp_face = sface[ii] if mode == "search" else None   # the published / TUM fits stay as they were
    result = {"dataset": dataset, "scene": scene, "reference": os.path.basename(ref), "mode": mode,
              "model_samples": int(len(mp)), "cloud_structural_points_used": int(len(sx))}

    if mode == "published":
        T_pub = np.eye(4)
        T_fit = icp(icp_src, tree, mp, mn, np.eye(4))
        result["published"] = stats(score(sx, tree, mn, np.eye(4)))
        result["free_icp_would_move"] = {"yaw_deg": round(float(np.degrees(np.arctan2(T_fit[1, 0], T_fit[0, 0]))), 3),
                                         "translation_m": [round(float(v), 4) for v in T_fit[:3, 3]],
                                         "after": stats(score(sx, tree, mn, T_fit))}
        # the refinement is offered next to the published alignment, never in place of it
        T_ref = np.linalg.inv(T_fit) @ T_init
        result["matrix_reference_to_cloud_refined"] = np.round(T_ref, 9).tolist()
        out_r = os.path.join(gt, "reference_aligned_refined" + (".gml" if is_gml else ".ifc"))
        (write_gml_aligned if is_gml else write_ifc_aligned)(ref, out_r, T_ref)
        rp, rn, _ = (gml_samples(out_r, 0.05) if is_gml else ifc_samples(out_r, 0.05))
        result["check_written_refined_model"] = stats(score(sx, cKDTree(rp), rn, np.eye(4)))
        T_c2m = T_pub
    elif mode == "tum":
        # z from a 1-D correlation of window / roof heights, xy from the shared CRS
        best = None
        for chan_c, chan_m in ((("window",), ("Window",)), (("wall", "window", "door"), ("WallSurface", "Window", "Door"))):
            a = mp[np.isin(mc, chan_m)]; b = sx[np.isin(scl, chan_c)]
            if len(a) > 100 and len(b) > 100:
                dz, sc_ = corr_shift(a, b, 0.05, dims=(2,))
                best = best or (float(dz[0]), chan_c)
        dz = best[0] if best else 0.0
        T0 = np.eye(4); T0[2, 3] = dz
        T_c2m = icp(icp_src, tree, mp, mn, T0)
        result["coarse_dz_m"] = round(dz, 3)
        result["coarse_from"] = best[1] if best else None
        result["fit"] = stats(score(sx, tree, mn, T_c2m))
    else:   # unknown frame
        th_c, th_m = dominant_yaw(sn), dominant_yaw(mn)
        cands = []
        for k in range(4):
            th = th_m - th_c + k * np.pi / 2
            R = rotz(th)
            rx = sx @ R.T
            planes = [("wall", "IfcWall"), ("door", "IfcDoor"), ("window", "IfcWindow")]
            shift_xy, tot = np.zeros(2), 0.0
            vert_c = np.abs(sn[:, 2]) < 0.3
            vert_m = np.abs(mn[:, 2]) < 0.3
            # xy: wall plan maps (the most reliable channel)
            mw = vert_m & np.char.startswith(mc.astype(str), "IfcWall")
            cw = vert_c & (scl == "wall")
            if mw.sum() < 100:
                mw = vert_m
            if cw.sum() < 100:
                cw = vert_c
            shift_xy, _ = corr_shift(mp[mw], rx[cw], 0.05, dims=(0, 1))
            # z: scanned floors against up-facing model faces, ceilings against down-facing ones (cloud normals
            # are unoriented, the class gives the facing); only without floor/ceiling labels all horizontals
            hz_c = np.abs(sn[:, 2]) > 0.9
            if (hz_c & (sface != 0)).sum() > 100:
                dz = z_shift([(mp[mn[:, 2] > 0.9, 2], rx[hz_c & (sface == 1), 2]),
                              (mp[mn[:, 2] < -0.9, 2], rx[hz_c & (sface == -1), 2])])
            else:
                dz = z_shift([(mp[np.abs(mn[:, 2]) > 0.9, 2], rx[hz_c, 2])])
            T0 = np.eye(4); T0[:3, :3] = R; T0[:3, 3] = [shift_xy[0], shift_xy[1], dz]
            T = icp(icp_src, tree, mp, mn, T0, facing=icp_face)
            r = score(icp_src, tree, mn, T, facing=icp_face)
            cands.append({"k": k, "yaw_deg": round(float(np.degrees(np.arctan2(T[1, 0], T[0, 0]))), 2),
                          "inliers_5cm": round(float(np.mean(r < .05)), 4), "T": T})
        cands.sort(key=lambda c: -c["inliers_5cm"])
        T_c2m = cands[0]["T"]
        result["candidates"] = [{k: v for k, v in c.items() if k != "T"} for c in cands]
        result["margin_to_runner_up"] = round(cands[0]["inliers_5cm"] - cands[1]["inliers_5cm"], 4)
        result["fit"] = stats(score(sx, tree, mn, T_c2m))
    # reference -> cloud: inverse of (cloud -> initial-model-frame) composed with T_init
    T_ref2cloud = np.linalg.inv(T_c2m) @ T_init
    result["matrix_reference_to_cloud"] = np.round(T_ref2cloud, 9).tolist()
    result["source"] = "published (dataset alignment)" if mode == "published" else "estimated (this script)"
    wall = scl == "wall"
    if wall.any():
        result["walls_only"] = stats(score(sx[wall], tree, mn, T_c2m))

    out_ref = os.path.join(gt, "reference_aligned" + (".gml" if is_gml else ".ifc"))
    if is_gml:
        write_gml_aligned(ref, out_ref, T_ref2cloud)
    else:
        result["ifc_root_placements_rewritten"] = write_ifc_aligned(ref, out_ref, T_ref2cloud)
    # verify the written model: re-sample it in the cloud frame and score the untouched cloud
    vp, vn, _ = (gml_samples(out_ref, 0.05) if is_gml else ifc_samples(out_ref, 0.05))
    vt = cKDTree(vp)
    result["check_written_model"] = stats(score(sx, vt, vn, np.eye(4)))
    result["horizontal"] = horizontal_check(sx, scl, vt, vn)
    overlay(os.path.join(gt, "alignment_overlay.png"), sx, vp,
            f"{dataset}/{scene}: {result['source']} | structural pts within 5 cm: "
            f"{result['check_written_model']['within_5cm']:.0%}, median {result['check_written_model']['median_cm']} cm")
    result["seconds"] = round(time.time() - t0, 1)
    with open(os.path.join(gt, "reference_to_cloud.json"), "w", encoding="utf-8") as f:
        json.dump(result, f, indent=1)
    w = result["check_written_model"]
    hz = "".join(f" | {k} median {v['median_cm']} cm dz {v['dz_cm']} cm" for k, v in result["horizontal"].items())
    print(f"  {dataset}/{scene}: {result['source'][:9]} within5cm {w['within_5cm']:.3f} median {w['median_cm']} cm "
          f"matched {w['matched_within_50cm']:.2f}{hz}"
          + (f" | margin {result['margin_to_runner_up']}" if "margin_to_runner_up" in result else "")
          + (f" | free ICP would move {result['free_icp_would_move']['translation_m']}, "
             f"yaw {result['free_icp_would_move']['yaw_deg']} deg" if mode == "published" else "")
          + f" ({result['seconds']} s)", flush=True)
    return result


MODES = {"cras_lab": "search", "livingbim": "search", "tum_facade": "tum", "dekh": "published", "bimnet": "published"}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dataset", choices=sorted(MODES))
    ap.add_argument("--scene", action="append", default=[])
    ap.add_argument("--root", default=DEFAULT_ROOT)
    a = ap.parse_args()
    for d in sorted(glob.glob(os.path.join(a.root, "benchmark", a.dataset, "*", "scene.json"))):
        d = os.path.dirname(d)
        if a.scene and os.path.basename(d) not in a.scene:
            continue
        register_scene(a.root, a.dataset, d, MODES[a.dataset])
    return 0


if __name__ == "__main__":
    sys.exit(main())
