# -*- coding: utf-8 -*-
"""Geometric verification: Validator (checks recorded into the job report) + distance helpers.

Every check appends {name, ok, detail, kind, s} to the report and returns ok (bool), so model
scripts can also branch on results. Checks never raise for a failed condition.

Geometry kinds: breps (Brep/Extrusion/Surface/SubD), meshes, curves, points. Contact and
crossing are detected exactly with Rhino intersections (BrepBrep, MeshMeshFast, CurveBrep,
MeshPolyline, CurveCurve); containment with IsPointInside; gaps by closest-point queries.
"""
import fnmatch
import functools
import time
from collections import OrderedDict

import Rhino
import Rhino.Geometry as rg
import scriptcontext as sc

from .metrics import as_brep, naked_edge_count, union_bbox, unit_abbr

MAX_DETAIL_ITEMS = 10


def _f(x):
    """Compact number formatting for check details."""
    try:
        x = float(x)
    except Exception:
        return str(x)
    if x == 0:
        return "0"
    if x == float("inf"):
        return "inf"
    if abs(x) >= 1:
        return ("%.3f" % x).rstrip("0").rstrip(".")
    return "%.4g" % x


def _geom(x):
    """Unwrap RhinoObject / ObjRef to its geometry."""
    if isinstance(x, rg.GeometryBase):
        return x
    g = getattr(x, "Geometry", None)
    if isinstance(g, rg.GeometryBase):
        return g
    if hasattr(x, "Geometry") and callable(getattr(x, "Geometry")):
        return x.Geometry()
    return x


def _more(items, limit=MAX_DETAIL_ITEMS):
    s = "; ".join(items[:limit])
    if len(items) > limit:
        s += "; ...+%d more (rh.py -v / --json for all)" % (len(items) - limit)
    return s


# --------------------------------------------------------------------------- per-geometry info

class _Info(object):
    """Cached facts about one geometry: kind, brep/mesh forms, bbox, samples, closedness."""
    __slots__ = ("g", "kind", "brep", "_mesh", "bbox", "_samples", "_surf", "closed", "pairs")

    def __init__(self, g):
        self.g = g
        self.brep = as_brep(g)
        if self.brep is not None:
            self.kind = "brep"
            self.closed = bool(self.brep.IsSolid)
        elif isinstance(g, rg.Mesh):
            self.kind = "mesh"
            self.closed = bool(g.IsClosed)
        elif isinstance(g, rg.Curve):
            self.kind = "curve"
            self.closed = False
        elif isinstance(g, (rg.Point, rg.PointCloud)):
            self.kind = "point"
            self.closed = False
        else:
            self.kind = "other"
            self.closed = False
        self.bbox = g.GetBoundingBox(True)
        self._mesh = None
        self._samples = None
        self._surf = None
        self.pairs = {}   # id(other geometry) -> cached Brep-Brep intersection (curves, points)

    @property
    def mesh(self):
        if self._mesh is None:
            if self.kind == "mesh":
                self._mesh = self.g
            elif self.kind == "brep":
                m = rg.Mesh()
                parts = rg.Mesh.CreateFromBrep(self.brep, rg.MeshingParameters.FastRenderMesh)
                for p in parts or []:
                    m.Append(p)
                self._mesh = m
        return self._mesh

    @property
    def samples(self):
        if self._samples is None:
            self._samples = _sample_points(self)
        return self._samples

    @property
    def surface_samples(self):
        """Samples that lie exactly on the geometry (no render-mesh face centres, which sit on chords
        and fall slightly inside curved surfaces)."""
        if self._surf is None:
            self._surf = _sample_points(self, face_centres=False)
        return self._surf

    def inside(self, pt, tol, strict=True):
        if not self.closed:
            return False
        if self.kind == "brep":
            return self.brep.IsPointInside(pt, tol, strict)
        if self.kind == "mesh":
            return self.g.IsPointInside(pt, tol, strict)
        return False

    def closest(self, pt):
        if self.kind == "brep":
            return self.brep.ClosestPoint(pt)
        if self.kind == "mesh":
            return self.g.ClosestPoint(pt)
        if self.kind == "curve":
            ok, t = self.g.ClosestPoint(pt)
            return self.g.PointAt(t) if ok else None
        if self.kind == "point":
            if isinstance(self.g, rg.Point):
                return self.g.Location
            i = self.g.ClosestPoint(pt)
            return self.g[i].Location if i >= 0 else None
        return None


def _sample_points(info, n_curve=64, face_centres=True):
    g = info.g
    if info.kind == "brep":
        b = info.brep
        pts = [v.Location for v in b.Vertices]
        for e in b.Edges:
            ts = e.DivideByCount(8, True)
            if ts:
                pts.extend(e.PointAt(t) for t in ts)
        m = info.mesh
        if m is not None:
            pts.extend(rg.Point3d(v) for v in m.Vertices)
            if face_centres:
                for fi in range(m.Faces.Count):
                    pts.append(m.Faces.GetFaceCenter(fi))
        return pts
    if info.kind == "mesh":
        pts = [rg.Point3d(v) for v in g.Vertices]
        if face_centres:
            for fi in range(g.Faces.Count):
                pts.append(g.Faces.GetFaceCenter(fi))
        return pts
    if info.kind == "curve":
        ts = g.DivideByCount(n_curve, True)
        pts = [g.PointAt(t) for t in ts] if ts else []
        pts.extend([g.PointAtStart, g.PointAtEnd])
        return pts
    if info.kind == "point":
        return [g.Location] if isinstance(g, rg.Point) else list(g.GetPoints())
    bb = info.bbox
    return list(bb.GetCorners()) if bb.IsValid else []


class _Cache(object):
    def __init__(self):
        self.d = {}

    def __call__(self, g):
        g = _geom(g)
        k = id(g)
        i = self.d.get(k)
        if i is None or i.g is not g:
            i = _Info(g)
            self.d[k] = i
        return i


def _bbox_gap(A, B):
    """Lower bound on distance from two BoundingBoxes (0 if they overlap)."""
    dx = max(0.0, max(A.Min.X - B.Max.X, B.Min.X - A.Max.X))
    dy = max(0.0, max(A.Min.Y - B.Max.Y, B.Min.Y - A.Max.Y))
    dz = max(0.0, max(A.Min.Z - B.Max.Z, B.Min.Z - A.Max.Z))
    return (dx * dx + dy * dy + dz * dz) ** 0.5


# --------------------------------------------------------------------------- exact contact / crossing

def _brep_brep(A, B, tol):
    """Cached Brep-Brep intersection: (curves list, points list); both empty if none/failed."""
    hit = A.pairs.get(id(B.g))
    if hit is not None:
        return hit
    hit = B.pairs.get(id(A.g))
    if hit is not None:
        return hit
    try:
        res = rg.Intersect.Intersection.BrepBrep(A.brep, B.brep, tol)
        hit = (list(res[1] or []), list(res[2] or [])) if res[0] else ([], [])
    except Exception:
        hit = ([], [])
    A.pairs[id(B.g)] = hit
    return hit


def _polyline(curve, tol):
    pl = curve.ToPolyline(max(tol * 10, 1e-6), 0.05, 0, 0)
    return pl


def _intersects(A, B, tol):
    """Exact test: do the two geometries touch or cross (share at least one point within tol)?"""
    ka, kb = A.kind, B.kind
    if ka == "curve" and kb != "curve":
        A, B, ka, kb = B, A, kb, ka
    try:
        if ka == "brep" and kb == "brep":
            crvs, pts = _brep_brep(A, B, tol)
            return bool(crvs) or bool(pts)
        if ka in ("brep", "mesh") and kb in ("brep", "mesh"):
            ma, mb = A.mesh, B.mesh
            if ma is None or mb is None:
                return False
            lines = rg.Intersect.Intersection.MeshMeshFast(ma, mb)
            return lines is not None and len(lines) > 0
        if kb == "curve":
            if ka == "brep":
                res = rg.Intersect.Intersection.CurveBrep(B.g, A.brep, tol)
                return bool(res[0]) and ((res[1] is not None and len(res[1]) > 0) or (res[2] is not None and len(res[2]) > 0))
            if ka == "mesh":
                pl = _polyline(B.g, tol)
                if pl is None:
                    return False
                res = rg.Intersect.Intersection.MeshPolyline(A.g, pl)
                pts = res[0] if isinstance(res, tuple) else res
                return pts is not None and len(pts) > 0
            if ka == "curve":
                ev = rg.Intersect.Intersection.CurveCurve(A.g, B.g, tol, tol)
                return ev is not None and ev.Count > 0
    except Exception:
        return False
    return False


def _one_way(A, B, limit=float("inf")):
    best = float("inf")
    for p in A.samples:
        q = B.closest(p)
        if q is None:
            continue
        d = p.DistanceTo(q)
        if d < best:
            best = d
            if best <= limit:
                break
    return best


def _distance(A, B, tol, stop_at=None):
    """Min distance between infos A and B: 0 if touching/crossing/nested. stop_at: early exit once
    a distance <= stop_at is found (callers that only need 'within tol')."""
    gap = _bbox_gap(A.bbox, B.bbox)
    if gap <= tol:
        if _intersects(A, B, tol):
            return 0.0
        # nested: one inside the other's closed volume (bboxes must overlap for that)
        for X, Y in ((A, B), (B, A)):
            if Y.closed and X.samples and any(Y.inside(p, tol, True) for p in X.samples[:2]):
                return 0.0
    # exact closest points for curves
    if A.kind == "curve" or B.kind == "curve":
        C, O = (A, B) if A.kind == "curve" else (B, A)
        try:
            res = C.g.ClosestPoints([O.g if O.kind != "brep" else O.brep])
            if res[0]:
                return res[1].DistanceTo(res[2])
        except Exception:
            pass
    lim = stop_at if stop_at is not None else -1.0
    d = _one_way(A, B, lim)
    if stop_at is not None and d <= stop_at:
        return d
    return min(d, _one_way(B, A, lim))


def distance(a, b, tol=None):
    """Approximate minimum distance between two geometries (0 if touching, crossing or nested).
    a/b: geometry, RhinoObject, or an object spec string ('part:legs[2]', 'id:3f2a9c...').
    Exact for contact/crossing; otherwise closest-point sampling (an upper bound)."""
    from . import core
    tol = tol if tol is not None else sc.doc.ModelAbsoluteTolerance
    cache = _Cache()
    return min(_distance(cache(ga), cache(gb), tol) for ga in _resolve(a) for gb in _resolve(b))


def _resolve(x):
    """Geometry list for an object spec string, RhinoObject, geometry, or a list of those.
    A spec that matches nothing raises (a typo must not read as 'no contact')."""
    from . import core
    if isinstance(x, str):
        objs = core.find(x, include_hidden=True)
        if not objs:
            raise ValueError("object spec %r matched nothing" % x)
        return [o.Geometry for o in objs]
    if isinstance(x, (list, tuple)):
        out = []
        for y in x:
            out.extend(_resolve(y))
        return out
    return [_geom(x)]


def contact_area(a, b, tol=None):
    """Coincident planar-face contact area between breps (geometry, RhinoObjects or object specs
    like 'part:post'): 0 for edge/point contact and for contact on curved faces."""
    tol = tol if tol is not None else sc.doc.ModelAbsoluteTolerance
    cache = _Cache()
    return sum(_contact_area(cache(ga), cache(gb), tol) for ga in _resolve(a) for gb in _resolve(b))


def _planar_faces(info, tol):
    """[(plane with outward normal, outer loop curve, face bbox)] for the planar faces of a brep."""
    pf = info.pairs.get("_planar")
    if pf is None:
        pf = []
        for f in info.brep.Faces:
            ok, pl = f.TryGetPlane(tol * 10)
            if not ok:
                continue
            if f.OrientationIsReversed:
                pl.Flip()
            loop = f.OuterLoop.To3dCurve() if f.OuterLoop is not None else None
            if loop is not None and loop.IsClosed:
                pf.append((pl, loop, loop.GetBoundingBox(True)))
        info.pairs["_planar"] = pf
    return pf


def _contact_area(A, B, tol):
    """Sum over pairs of coplanar, opposed planar faces of the area of their overlap (2D boolean of
    the outer loops). Handles multi-face contact such as a seat notched around a post."""
    if A.kind != "brep" or B.kind != "brep" or _bbox_gap(A.bbox, B.bbox) > tol * 10:
        return 0.0
    area = 0.0
    for pa, ca, ba in _planar_faces(A, tol):
        for pb, cb, bb in _planar_faces(B, tol):
            if _bbox_gap(ba, bb) > tol * 10:
                continue
            if rg.Vector3d.Multiply(pa.Normal, pb.Normal) > -0.999:     # faces must face each other
                continue
            if abs(pa.DistanceTo(pb.Origin)) > tol * 10:
                continue
            try:
                inter = rg.Curve.CreateBooleanIntersection(ca, cb, tol)
            except Exception:
                inter = None
            for c in inter or []:
                amp = rg.AreaMassProperties.Compute(c)
                if amp:
                    area += abs(amp.Area)
    return area


# --------------------------------------------------------------------------- volume overlap

def _volume_of(info):
    try:
        vmp = rg.VolumeMassProperties.Compute(info.brep if info.kind == "brep" else info.g)
        return abs(vmp.Volume) if vmp else 0.0
    except Exception:
        return 0.0


def _sampled_overlap(A, B, ib, tol, n):
    ib = rg.BoundingBox(ib.Min, ib.Max)
    ib.Inflate(-4 * tol)
    if not ib.IsValid:
        return 0.0
    hits = 0
    for i in range(n):
        for j in range(n):
            for k in range(n):
                p = rg.Point3d(ib.Min.X + (i + 0.5) * (ib.Max.X - ib.Min.X) / n,
                               ib.Min.Y + (j + 0.5) * (ib.Max.Y - ib.Min.Y) / n,
                               ib.Min.Z + (k + 0.5) * (ib.Max.Z - ib.Min.Z) / n)
                if A.inside(p, tol, True) and B.inside(p, tol, True):
                    hits += 1
    return ib.Volume * hits / float(n ** 3)


def _normal_at(info, p):
    """Outward surface normal of a closed brep/mesh at (near) point p."""
    try:
        if info.kind == "brep":
            res = info.brep.ClosestPoint(p, 0.0)
            # (ok, closestPoint, componentIndex, s, t, normal)
            if res[0]:
                n = rg.Vector3d(res[5])
                if n.Unitize():
                    return n
        elif info.kind == "mesh":
            if info.g.Normals.Count != info.g.Vertices.Count:
                info.g.Normals.ComputeNormals()
            mp = info.g.ClosestMeshPoint(p, 0.0)
            if mp is not None:
                n = rg.Vector3d(info.g.NormalAt(mp))
                if n.Unitize():
                    return n
    except Exception:
        pass
    return None


def _crossing_points(A, B, tol):
    """Sample points on the intersection curves of two closed solids (empty = disjoint or nested)."""
    pts = []
    try:
        if A.kind == "brep" and B.kind == "brep":
            crvs, ipts = _brep_brep(A, B, tol)
            for c in crvs:
                ts = c.DivideByCount(8, True)
                pts.extend(c.PointAt(t) for t in (ts or [c.Domain.Mid]))
            pts.extend(ipts)
        else:
            ma, mb = A.mesh, B.mesh
            lines = rg.Intersect.Intersection.MeshMeshFast(ma, mb) if (ma is not None and mb is not None) else None
            for ln in lines or []:
                pts.extend([ln.From, ln.PointAt(0.5), ln.To])
    except Exception:
        pass
    return pts


def _overlap_evidence(A, B, pts, tol):
    """Cheap, local proof of shared volume. At a point on the intersection curves, step against
    both outward normals: for a transversal crossing that point lies inside both solids; for face
    contact the normals are opposite and there is nothing to step into. Also any sample point of
    one solid strictly inside the other."""
    # Absolute, tolerance-scale step: any overlap deeper than ~0.02 mm (at tol 0.001) is found,
    # however large the parts are; a step relative to part size would jump over shallow overlaps.
    eps = 20 * tol
    for p in pts:
        na, nb = _normal_at(A, p), _normal_at(B, p)
        if na is None or nb is None:
            continue
        s = na + nb
        if s.Length < 1e-3:
            continue          # opposite normals: coincident-face contact
        s.Unitize()
        q = p - s * eps
        if A.inside(q, tol, True) and B.inside(q, tol, True):
            return True
    deep = 10 * tol   # on-surface samples of a coincident face sit ~0 from the other surface
    for X, Y in ((A, B), (B, A)):
        for p in X.surface_samples:
            if Y.inside(p, deep, True):
                return True
    return False


def overlap_volume(A, B, tol):
    """Volume shared by two closed solids (breps or meshes). 0 when disjoint/touching; None if
    either is not closed. A/B are _Info objects. The exact (slow) boolean runs only when there is
    local evidence of overlap, so correct, merely-touching models stay fast."""
    if not (A.closed and B.closed):
        return None
    ib = rg.BoundingBox.Intersection(A.bbox, B.bbox)
    if not ib.IsValid:
        return 0.0
    s = 2 * tol
    if (ib.Max.X - ib.Min.X) <= s or (ib.Max.Y - ib.Min.Y) <= s or (ib.Max.Z - ib.Min.Z) <= s:
        return 0.0   # bboxes only touch: no shared volume possible
    pts = _crossing_points(A, B, tol)
    if not pts:
        # disjoint or nested
        if A.samples and B.inside(A.samples[0], tol, True):
            return _volume_of(A)
        if B.samples and A.inside(B.samples[0], tol, True):
            return _volume_of(B)
        return 0.0
    if not _overlap_evidence(A, B, pts, tol):
        return 0.0
    if A.kind == "brep" and B.kind == "brep":
        try:
            r = rg.Brep.CreateBooleanIntersection(A.brep, B.brep, tol)
        except Exception:
            r = None
        if r is not None:
            vol = 0.0
            for x in r:
                vmp = rg.VolumeMassProperties.Compute(x)
                if vmp:
                    vol += abs(vmp.Volume)
            return vol
        return _sampled_overlap(A, B, ib, tol, 9)
    return _sampled_overlap(A, B, ib, tol, 12)


MESH_TO_BREP_MAX_FACES = 4000


def _as_brep_any(info):
    """Brep form of a brep, or of a (not too large) mesh via Brep.CreateFromMesh; None otherwise."""
    if info.kind == "brep":
        return info.brep
    if info.kind == "mesh":
        b = info.pairs.get("_mesh_brep")
        if b is None and info.g.Faces.Count <= MESH_TO_BREP_MAX_FACES:
            try:
                b = rg.Brep.CreateFromMesh(info.g, True)
            except Exception:
                b = None
            info.pairs["_mesh_brep"] = b
        return b
    return None


def _curve_penetrates(S, C, tol):
    """Exact: split the curve at its crossings with S and test each piece's midpoint."""
    crv = C.g
    ts = []
    try:
        if S.kind == "brep":
            res = rg.Intersect.Intersection.CurveBrep(crv, S.brep, tol, sc.doc.ModelAngleToleranceRadians)
            ts = list(res[1] or []) if res[0] else []
        elif S.kind == "mesh":
            pl = _polyline(crv, tol)
            res = rg.Intersect.Intersection.MeshPolyline(S.g, pl) if pl is not None else None
            pts = (res[0] if isinstance(res, tuple) else res) or []
            for p in pts:
                ok, t = crv.ClosestPoint(p)
                if ok:
                    ts.append(t)
    except Exception:
        return None
    params = sorted(set([crv.Domain.T0, crv.Domain.T1] + ts))
    for a, b in zip(params, params[1:]):
        if b - a <= 1e-12:
            continue
        if S.inside(crv.PointAt(0.5 * (a + b)), tol, True):
            return True
    return False


def _penetrates(S, O, tol):
    """Does non-volumetric geometry O (open brep/mesh, curve) pass through the interior of the
    closed solid S? Contact on S's boundary is not penetration. None = cannot judge."""
    if O.kind == "curve":
        return _curve_penetrates(S, O, tol)
    Sb, Ob = _as_brep_any(S), _as_brep_any(O)
    if Sb is None or Ob is None:
        return None
    try:
        pieces = Ob.Split(Sb, tol)
    except Exception:
        pieces = None
    faces = []
    if pieces and len(pieces) > 0:
        for pc in pieces:
            faces.extend(pc.Faces)
    else:   # no split: O is wholly inside or wholly outside (or only touches)
        faces = list(Ob.Faces)
    for f in faces:
        pt = _face_interior_point(f)
        if pt is not None and S.inside(pt, tol, True):
            return True
    return False


def _face_interior_point(face):
    dom_u, dom_v = face.Domain(0), face.Domain(1)
    for fu, fv in ((0.5, 0.5), (0.25, 0.25), (0.75, 0.75), (0.25, 0.75), (0.75, 0.25), (0.5, 0.2), (0.2, 0.5)):
        u, v = dom_u.ParameterAt(fu), dom_v.ParameterAt(fv)
        if face.IsPointOnFace(u, v) == rg.PointFaceRelation.Interior:
            return face.PointAt(u, v)
    try:
        amp = rg.AreaMassProperties.Compute(face.DuplicateFace(False))
        if amp:
            ok, u, v = face.ClosestPoint(amp.Centroid)
            if ok:
                return face.PointAt(u, v)
    except Exception:
        pass
    return None


# --------------------------------------------------------------------------- validator

def _timed(fn):
    @functools.wraps(fn)
    def wrapper(self, *a, **kw):
        n0 = len(self.ctx.report["checks"])
        t0 = time.time()
        try:
            return fn(self, *a, **kw)
        finally:
            dt = round(time.time() - t0, 3)
            for c in self.ctx.report["checks"][n0:]:
                c["s"] = dt
    return wrapper


class Validator(object):
    """Records named checks. Part refs: part name / fnmatch glob ('col*') / 'part[i]', geometry,
    a RhinoObject, or a list of those. Without a model (exec cells), strings are object specs
    ('part:legs', 'layer:Walls'). Every check accepts name= (report label)."""

    def __init__(self, m=None, ctx=None):
        from .core import current
        self.m = m
        self._ctx = ctx or (m.ctx if m is not None else current())
        self.tol = sc.doc.ModelAbsoluteTolerance
        self.contact_tol = 10 * self.tol
        self.u = unit_abbr()
        self.cache = _Cache()

    @property
    def ctx(self):
        self._ctx.ensure_open()
        return self._ctx

    # ---- plumbing
    def _rec(self, name, ok, detail="", kind="check"):
        self.ctx.report["checks"].append(OrderedDict([("name", str(name)), ("ok", bool(ok)),
                                                      ("detail", str(detail)), ("kind", kind)]))
        return bool(ok)

    def items(self, ref):
        """[(label, geometry)] for a part ref (use m.get(part) or v.geoms(ref) for plain geometry)."""
        if ref is None:
            out = []
            for k, gs in (self.m.parts.items() if self.m else []):
                if k != "_labels":
                    out.extend(("%s[%d]" % (k, i) if len(gs) > 1 else k, g) for i, g in enumerate(gs))
            return out
        if isinstance(ref, (list, tuple)):
            out = []
            for r in ref:
                out.extend(self.items(r))
            return out
        g = _geom(ref)
        if isinstance(g, rg.GeometryBase):
            name = getattr(getattr(ref, "Attributes", None), "Name", None)
            return [(name or type(g).__name__, g)]
        if isinstance(ref, str):
            if self.m is None:
                from . import core
                return [(o.Attributes.Name or str(o.Id)[:8], o.Geometry) for o in core.find(ref)]
            import re
            mi = re.match(r"^(.*)\[(\d+)\]$", ref)
            out = []
            for k, gs in self.m.parts.items():
                if mi:
                    if (k == mi.group(1) or fnmatch.fnmatch(k, mi.group(1))) and int(mi.group(2)) < len(gs):
                        out.append(("%s[%s]" % (k, mi.group(2)), gs[int(mi.group(2))]))
                elif k == ref or fnmatch.fnmatch(k, ref):
                    out.extend(("%s[%d]" % (k, i) if len(gs) > 1 else k, g) for i, g in enumerate(gs))
            return out
        raise TypeError("bad part ref %r" % (ref,))

    def geoms(self, ref):
        """Plain geometry list for a part ref."""
        return [g for _, g in self.items(ref)]

    def _need(self, name, ref):
        it = self.items(ref)
        if not it:
            self._rec(name, False, "no geometry for part ref %r (known parts: %s)"
                      % (ref, list(self.m.parts.keys()) if self.m else "use an object spec like 'part:x'"))
        return it

    def bbox_of(self, ref):
        return union_bbox(self.geoms(ref))

    def distance(self, a, b):
        """Min distance between any item of a and any item of b (0 = touching/crossing/nested)."""
        best = float("inf")
        for _, ga in self.items(a):
            for _, gb in self.items(b):
                best = min(best, _distance(self.cache(ga), self.cache(gb), self.tol))
        return best

    def contact_area(self, a, b):
        """Total coincident-face contact area between items of a and items of b (breps)."""
        tot = 0.0
        for _, ga in self.items(a):
            for _, gb in self.items(b):
                A, B = self.cache(ga), self.cache(gb)
                if _bbox_gap(A.bbox, B.bbox) <= self.contact_tol:
                    tot += _contact_area(A, B, self.tol)
        return tot

    # ---- generic
    @_timed
    def check(self, name, ok, detail=""):
        return self._rec(name, ok, detail)

    @_timed
    def approx(self, name, actual, expected, tol=None, rel=None):
        if tol is None:
            tol = abs(expected) * rel if rel is not None else self.contact_tol
        ok = abs(float(actual) - float(expected)) <= tol
        return self._rec(name, ok, "actual %s, expected %s +/- %s %s" % (_f(actual), _f(expected), _f(tol), self.u))

    @_timed
    def between(self, name, value, lo=None, hi=None):
        ok = (lo is None or value >= lo) and (hi is None or value <= hi)
        return self._rec(name, ok, "value %s, allowed [%s, %s]" % (_f(value), "-inf" if lo is None else _f(lo),
                                                                  "inf" if hi is None else _f(hi)))

    @_timed
    def count(self, part=None, n=None, min=None, max=None, name=None, ref=None):
        part = ref if ref is not None else part
        c = len(self.items(part))
        ok = (n is None or c == n) and (min is None or c >= min) and (max is None or c <= max)
        want = ("== %d" % n) if n is not None else "in [%s, %s]" % (min, max)
        return self._rec(name or "count(%s)" % part, ok, "count %d, expected %s" % (c, want))

    # ---- solids
    @_timed
    def solid(self, part=None, name=None, ref=None):
        part = ref if ref is not None else part
        name = name or "closed solid: %s" % part
        it = self._need(name, part)
        if not it:
            return False
        bad = []
        for lab, g in it:
            b = as_brep(g)
            if b is not None:
                if not b.IsSolid:
                    bad.append("%s open (%d naked edges)" % (lab, naked_edge_count(b)))
                elif b.SolidOrientation == rg.BrepSolidOrientation.Inward:
                    bad.append("%s inside-out" % lab)
            elif isinstance(g, rg.Mesh):
                if not g.IsClosed:
                    bad.append("%s open mesh" % lab)
            else:
                bad.append("%s is %s, not a solid" % (lab, type(g).__name__))
        return self._rec(name, not bad, _more(bad) if bad else "%d solid(s)" % len(it))

    def semantic(self, part=None, classes=None, name=None, ref=None, _kind="check"):
        """Every item carries a semantic class (m.add(..., semantic=...)) that is in `classes`
        (default: the vocabulary declared with model(classes=...); None = any class)."""
        part = ref if ref is not None else part
        if classes is None and self.m is not None:
            classes = self.m.classes
        vocab = None if classes is None else set(
            (c.get("name") if isinstance(c, dict) else c) for c in classes)
        name = name or ("semantic class from the vocabulary: %s" % (part or "all components"))
        if self.m is None:
            from . import core
            it = [(o.Attributes.Name or str(o.Id)[:8], o.Attributes.GetUserString(core.TAG_CLASS))
                  for o in core.find(part or "all")]
        else:
            lookup = {}
            for k, sems in self.m.semantics.items():
                for i, s in enumerate(sems):
                    lookup["%s[%d]" % (k, i)] = s
                if len(sems) == 1:
                    lookup[k] = sems[0]
            it = [(lab, lookup.get(lab)) for lab, _ in self.items(part)]
        if not it:
            return self._rec(name, False, "no geometry for part ref %r" % (part,), kind=_kind)
        missing, unknown, counts = [], [], OrderedDict()
        for lab, s in it:
            if not s:
                missing.append(lab)
            elif vocab is not None and s not in vocab:
                unknown.append("%s=%r" % (lab, s))
            else:
                counts[s] = counts.get(s, 0) + 1
        bad = []
        if missing:
            bad.append("no semantic class: " + _more(missing))
        if unknown:
            bad.append("not in the vocabulary %s: %s" % (sorted(vocab), _more(unknown)))
        detail = "; ".join(bad) if bad else "%d component(s): %s" % (
            len(it), ", ".join("%s %d" % kv for kv in counts.items()))
        return self._rec(name, not bad, detail, kind=_kind)

    @_timed
    def volume(self, part=None, expected=None, rel=0.01, tol=None, name=None, ref=None):
        part = ref if ref is not None else part
        name = name or "volume: %s" % part
        it = self._need(name, part)
        if not it:
            return False
        vol = 0.0
        for lab, g in it:
            info = self.cache(g)
            if not info.closed:
                return self._rec(name, False, "%s is not a closed solid; volume undefined" % lab)
            vol += _volume_of(info)
        if tol is None:
            tol = abs(expected) * rel
        return self._rec(name, abs(vol - expected) <= tol,
                         "volume %s, expected %s +/- %s %s3" % (_f(vol), _f(expected), _f(tol), self.u))

    # ---- placement
    @_timed
    def bbox(self, part=None, size=None, min=None, max=None, tol=None, name=None, ref=None):
        """size/min/max: [x, y, z] with None to skip an axis."""
        part = ref if ref is not None else part
        name = name or "bbox: %s" % part
        it = self._need(name, part)
        if not it:
            return False
        tol = self.contact_tol if tol is None else tol
        bb = union_bbox([g for _, g in it])
        act_size = [bb.Max.X - bb.Min.X, bb.Max.Y - bb.Min.Y, bb.Max.Z - bb.Min.Z]
        act_min = [bb.Min.X, bb.Min.Y, bb.Min.Z]
        act_max = [bb.Max.X, bb.Max.Y, bb.Max.Z]
        errs = []
        for label, want, act in (("size", size, act_size), ("min", min, act_min), ("max", max, act_max)):
            if want is None:
                continue
            for ax, w, a in zip("xyz", want, act):
                if w is not None and abs(a - w) > tol:
                    errs.append("%s.%s %s != %s" % (label, ax, _f(a), _f(w)))
        detail = "; ".join(errs) if errs else "size %s x %s x %s %s" % (_f(act_size[0]), _f(act_size[1]),
                                                                        _f(act_size[2]), self.u)
        return self._rec(name, not errs, detail)

    @_timed
    def on_ground(self, part=None, z=0.0, tol=None, name=None, ref=None):
        """Lowest point of part (default: whole model) sits at z, nothing below it."""
        part = ref if ref is not None else part
        name = name or "on ground (z=%s): %s" % (_f(z), part or "model")
        it = self._need(name, part)
        if not it:
            return False
        tol = self.contact_tol if tol is None else tol
        zmin = union_bbox([g for _, g in it]).Min.Z
        return self._rec(name, abs(zmin - z) <= tol, "min z %s, expected %s" % (_f(zmin), _f(z)))

    @_timed
    def touching(self, a, b, tol=None, name=None, each=True, every_b=False, min_area=None):
        """each=True: every item of a touches (or crosses) at least one item of b.
        every_b=True: every item of a touches EVERY item of b (e.g. a rail and both its posts).
        each=False: at least one pair touches.
        min_area: also require coincident-face contact of at least this area (breps) -- tells face
        contact from edge/point contact."""
        name = name or "touching: %s -> %s" % (a, b)
        ia, ib = self._need(name, a), self._need(name, b)
        if not ia or not ib:
            return False
        tol = self.contact_tol if tol is None else tol
        B = [(lb, self.cache(gb)) for lb, gb in ib]
        bad, worst_ok, reached = [], 0.0, []
        any_ok = False
        for la, ga in ia:
            A = self.cache(ga)
            cands = sorted(B, key=lambda t: _bbox_gap(A.bbox, t[1].bbox))
            if every_b:
                fails, hits = [], []
                for lb, Bi in cands:
                    d = _distance(A, Bi, tol, stop_at=tol)
                    area = _contact_area(A, Bi, self.tol) if (min_area and d <= tol) else None
                    if d > tol:
                        fails.append("%s gap %s" % (lb, _f(d)))
                    elif min_area and area < min_area:
                        fails.append("%s contact area %s < %s" % (lb, _f(area), _f(min_area)))
                    else:
                        hits.append(lb + (" (%s %s2)" % (_f(area), self.u) if area is not None else ""))
                if fails:
                    bad.append((1, "%s: %s" % (la, ", ".join(fails))))
                else:
                    any_ok = True
                    reached.append("%s -> %s" % (la, ", ".join(hits)))
                continue
            # nearest-first search; `best` (the pruning bound) only tracks real gaps, so a contact
            # with too little area never stops the search for a face contact further down the list
            best, best_lb, ok_here, small = float("inf"), None, False, None
            for lb, Bi in cands:
                g = _bbox_gap(A.bbox, Bi.bbox)
                if g > tol and g >= best:
                    break
                d = _distance(A, Bi, tol, stop_at=tol)
                if d <= tol:
                    if min_area:
                        area = _contact_area(A, Bi, self.tol)
                        if area >= min_area:
                            ok_here = True
                            break
                        if small is None or area > small[1]:
                            small = (lb, area)
                        continue
                    ok_here = True
                    best = d
                    break
                if d < best:
                    best, best_lb = d, lb
            if ok_here:
                any_ok = True
                worst_ok = max(worst_ok, best if best != float("inf") else 0.0)
            elif small is not None:
                bad.append((0.0, "%s touches %s but face contact is only %s %s2" % (la, small[0], _f(small[1]), self.u)))
            else:
                bad.append((best, "%s gap %s %s to %s" % (la, _f(best), self.u, best_lb)))
        if not each and not every_b:
            return self._rec(name, any_ok, "at least one pair touches" if any_ok else
                             "no pair touches; closest: " + _more([s for _, s in sorted(bad)], 3))
        if bad:
            bad.sort(key=lambda t: -t[0])
            what = ("lack face contact >= %s %s2 or touch nothing" % (_f(min_area), self.u)) if min_area else "not touching"
            return self._rec(name, False, "%d/%d %s: %s" % (len(bad), len(ia), what, _more([s for _, s in bad])))
        extra = " with face contact >= %s %s2" % (_f(min_area), self.u) if min_area else ""
        if every_b:
            return self._rec(name, True, "all %d touch every support%s: %s" % (len(ia), extra, _more(reached, 6)))
        return self._rec(name, True, "all %d touch%s (max gap %s %s)" % (len(ia), extra, _f(worst_ok), self.u))

    @_timed
    def no_clash(self, a, b=None, tol=None, min_volume=None, name=None):
        """No shared volume between items of a and b (or among items of a if b is None).
        Touching is fine. Closed solids: overlap volume. Open surface / curve vs solid: clash
        only if it passes through the solid's interior. Open vs open: crossings are reported as
        a warning (no volume to judge), not a failure."""
        name = name or ("no clash: %s" % a if b is None else "no clash: %s <-> %s" % (a, b))
        ia = self._need(name, a)
        ib = ia if b is None else self._need(name, b)
        if not ia or not ib:
            return False
        tol = self.tol if tol is None else tol
        clashes, crossings = [], []
        for i, (la, ga) in enumerate(ia):
            A = self.cache(ga)
            for j, (lb, gb) in enumerate(ib):
                if b is None and j <= i:
                    continue
                if ga is gb:
                    continue
                Bi = self.cache(gb)
                if _bbox_gap(A.bbox, Bi.bbox) > tol:
                    continue
                if A.closed and Bi.closed:
                    vol = overlap_volume(A, Bi, tol)
                    thr = min_volume if min_volume is not None else max(
                        1e-6 * min(_volume_of(A), _volume_of(Bi)), tol ** 3 * 1000)
                    if vol is not None and vol > thr:
                        clashes.append((vol, "%s x %s (%s %s3)" % (la, lb, _f(vol), self.u)))
                elif A.closed or Bi.closed:
                    S, O = (A, Bi) if A.closed else (Bi, A)
                    pen = _penetrates(S, O, tol)
                    if pen:
                        clashes.append((float("inf"), "%s x %s (%s passes through the solid)"
                                        % (la, lb, la if O is A else lb)))
                    elif pen is None and _intersects(A, Bi, tol):
                        clashes.append((float("inf"), "%s x %s (cannot judge this geometry pair -- counted as a "
                                        "clash; model it as solids or check it differently)" % (la, lb)))
                elif _intersects(A, Bi, tol):
                    crossings.append("%s x %s" % (la, lb))
        clashes.sort(key=lambda t: -t[0])
        if crossings:
            self.ctx.warn("%s: open (non-solid) geometry meets/crosses, volume not judgeable: %s"
                          % (name, _more(crossings)))
        detail = _more([c[1] for c in clashes]) if clashes else "no overlaps"
        if clashes:
            detail = "%d clash(es): %s" % (len(clashes), detail)
        return self._rec(name, not clashes, detail)

    @_timed
    def connected(self, parts=None, tol=None, name=None, ref=None, part=None):
        """All items (of the given parts, default whole model) form one touching cluster
        -- catches floating / detached pieces."""
        parts = ref if ref is not None else (part if part is not None else parts)
        name = name or "connected: %s" % (parts or "model")
        it = self._need(name, parts)
        if not it:
            return False
        tol = self.contact_tol if tol is None else tol
        infos = [self.cache(g) for _, g in it]
        n = len(it)
        parent = list(range(n))

        def find(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        for i in range(n):
            for j in range(i + 1, n):
                if find(i) == find(j):
                    continue
                if _bbox_gap(infos[i].bbox, infos[j].bbox) > tol:
                    continue
                if _distance(infos[i], infos[j], tol, stop_at=tol) <= tol:
                    parent[find(i)] = find(j)
        groups = OrderedDict()
        for i in range(n):
            groups.setdefault(find(i), []).append(it[i][0])
        gl = sorted(groups.values(), key=len, reverse=True)
        if len(gl) == 1:
            return self._rec(name, True, "%d items in one cluster" % n)
        islands = ["[" + ", ".join(g[:6]) + (" ...+%d" % (len(g) - 6) if len(g) > 6 else "") + "]" for g in gl[1:]]
        return self._rec(name, False, "%d clusters; main has %d items; detached: %s"
                         % (len(gl), len(gl[0]), _more(islands, 6)))


# --------------------------------------------------------------------------- automatic checks

def auto_checks(v, m):
    """Run on every model: cheap sanity checks that catch the most common silent failures."""
    items = v.items(None)
    v._rec("model produced geometry", len(items) > 0, "%d objects" % len(items), kind="auto")
    if not items:
        return
    invalid, inward, open_b, tiny, dups = [], [], [], [], []
    huge = False
    seen = {}
    tol = v.tol
    open_ok = getattr(m, "open_ok", set())
    for lab, g in items:
        if not g.IsValid:
            invalid.append(lab)
        b = as_brep(g)
        if b is not None:
            if b.IsSolid and b.SolidOrientation == rg.BrepSolidOrientation.Inward:
                inward.append(lab)
            if not b.IsSolid and lab.split("[")[0] not in open_ok:
                open_b.append("%s (%d naked edges)" % (lab, naked_edge_count(b)))
        bb = g.GetBoundingBox(True)
        if bb.IsValid:
            if bb.Diagonal.Length < 10 * tol and not isinstance(g, (rg.Point, rg.TextDot)):
                tiny.append(lab)
            if max(abs(bb.Min.X), abs(bb.Min.Y), abs(bb.Min.Z), abs(bb.Max.X), abs(bb.Max.Y), abs(bb.Max.Z)) > 1e7:
                huge = True
            key = (type(g).__name__,) + tuple(round(c / (tol * 100)) for c in
                                              (bb.Min.X, bb.Min.Y, bb.Min.Z, bb.Max.X, bb.Max.Y, bb.Max.Z))
            if key in seen:
                dups.append("%s == %s" % (lab, seen[key]))
            else:
                seen[key] = lab
    v._rec("all geometry valid", not invalid, _more(invalid) or "ok", kind="auto")
    v._rec("no inside-out solids", not inward, _more(inward) or "ok", kind="auto")
    if getattr(m, "classes", None) is not None:
        v.semantic(name="every component has a semantic class from the vocabulary", _kind="auto")
    if open_b:
        v.ctx.warn("open (non-solid) breps: %s" % _more(open_b, 8))
    if tiny:
        v.ctx.warn("degenerate/tiny objects (bbox < 10*tol): %s" % _more(tiny, 8))
    if huge:
        v.ctx.warn("coordinates beyond 1e7 -- unit mistake?")
    if dups:
        v.ctx.warn("possible duplicate objects (same type+bbox): %s" % _more(dups, 8))
