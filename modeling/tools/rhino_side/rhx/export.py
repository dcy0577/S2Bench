# -*- coding: utf-8 -*-
"""Scan-to-BIM submission exporter, Rhino side: runs INSIDE Rhino 8 (CPython 3.9, RhinoCommon).

The workspace command `python tools/rh.py export OUT_DIR` invokes this exporter inside Rhino.
OPTS = {"out_dir", "classes" (class names or None), "include_hidden", "tol_m", "exporter"}.
Writes OUT/geometry.obj and OUT/submission.json with one `o cNNNNN` per
component, global 1-based indices, triangles, metres, Z up, no offset. RESULT = short summary dict.

One component per Brep / Extrusion / Surface / SubD / Mesh object and per block instance (nested geometry meshed
in the definition frame, the MESH mapped by the instance transform, recursively). Each component is meshed and
welded near the origin and shifted back when written (georeferenced coordinates). Curves, points, point clouds,
annotations, text dots, lights and clipping planes are skipped; so are hidden objects and objects on off layers
unless include_hidden.
Class tag: user text scan2bim.class > rhx.class > (with classes) the layer's leaf name if it is a class name.
"""
import json
import math
import os
import re

import Rhino
import Rhino.Geometry as rg
import scriptcontext as sc
import System

OPTS = globals().get("OPTS") or {}
CLASS_KEYS = ("scan2bim.class", "rhx.class")
IFC_KEY = "scan2bim.ifc"
MAX_DEPTH = 32              # block nesting guard


def norm(name):
    """Same key as scan2bim_eval.vocab.norm: case-insensitive, '_', '-' and whitespace equivalent."""
    return " ".join(t for t in re.split(r"[\s_\-]+", str(name).strip().lower()) if t)


def unit_scale(doc):
    """Metres per model unit."""
    us = doc.ModelUnitSystem
    if us == Rhino.UnitSystem.CustomUnits:
        ok, _name, _abbr, mpu = doc.GetCustomUnitSystem(True)
        if ok and mpu > 0:
            return float(mpu)
        raise RuntimeError("custom model units without a metres-per-unit factor")
    s = Rhino.RhinoMath.UnitScale(us, Rhino.UnitSystem.Meters)
    if not (s > 0) or math.isinf(s):
        raise RuntimeError("cannot convert model units %s to metres" % us)
    return float(s)


def meshing_parameters(tol):
    """tol: max distance mesh <-> surface in model units. Rhino's Tolerance bounds the edge-to-surface distance
    only; triangle interiors on doubly curved faces deviate up to ~2x that (measured with tol = 1 mm: Tolerance
    1 mm -> 1.28 mm on a sphere; 0.5 mm -> 0.98 mm on a filleted box; 0.4 mm -> <= 0.6 mm on sphere, torus, pipe,
    fillets, SubD), hence 0.4 * tol. Planar faces get minimal triangulations (SimplePlanes); seams are not
    jagged, so the face meshes of a closed Brep share their edge vertices (watertight)."""
    mp = rg.MeshingParameters()
    mp.Tolerance = 0.4 * tol
    mp.RelativeTolerance = 0.0
    mp.MinimumTolerance = 0.0
    mp.GridAngle = math.radians(20.0)
    mp.RefineAngle = math.radians(20.0)
    mp.GridAspectRatio = 0.0
    mp.GridMinCount = 0
    mp.GridMaxCount = 0
    mp.MaximumEdgeLength = 0.0
    mp.MinimumEdgeLength = tol * 0.01
    mp.RefineGrid = True
    mp.SimplePlanes = True
    mp.JaggedSeams = False
    mp.ClosedObjectPostProcess = True
    mp.ComputeCurvature = False
    mp.DoublePrecision = True
    return mp


def finish(mesh):
    """Weld identical vertices, triangulate, drop degenerate faces. Returns the mesh or None if empty.
    Rhino compares SINGLE-precision vertices here (and in IsClosed), so call it near the origin only: at
    georeferenced coordinates (float spacing 6 cm at 690000) it would merge distinct vertices."""
    if mesh is None or mesh.Faces.Count == 0:
        return None
    mesh.Vertices.CombineIdentical(True, True)
    mesh.Faces.ConvertQuadsToTriangles()
    mesh.Faces.CullDegenerateFaces()
    mesh.Vertices.CullUnused()
    mesh.Compact()
    return mesh if mesh.Faces.Count else None


def join(meshes):
    out = rg.Mesh()
    out.Vertices.UseDoublePrecisionVertices = True
    for m in meshes:
        if m is not None and m.Faces.Count:
            out.Append(m)
    return out


def to_brep(geo):
    if isinstance(geo, rg.Brep):
        return geo
    if isinstance(geo, rg.Extrusion):
        return geo.ToBrep(True)
    if isinstance(geo, rg.Surface):
        return rg.Brep.CreateFromSurface(geo)
    if isinstance(geo, rg.SubD):
        return geo.ToBrep(rg.SubDToBrepOptions.Default)
    return None


def stretch(xform):
    """Upper bound of the largest singular value of xform's linear part, i.e. of how much it lengthens a distance
    (Gershgorin bound on M^T M; exact for similarities)."""
    m = [[getattr(xform, "M%d%d" % (i, j)) for j in range(3)] for i in range(3)]
    mtm = [[sum(m[k][i] * m[k][j] for k in range(3)) for j in range(3)] for i in range(3)]
    return math.sqrt(max(sum(abs(v) for v in row) for row in mtm))


def translation(p, sign=1.0):
    return rg.Transform.Translation(sign * p.X, sign * p.Y, sign * p.Z)


def geometry_mesh(geo, tol, xform=None):
    """Mesh one piece of geometry (tol: max deviation in model units) and map the MESH with xform (geometry ->
    output frame, which should lie near the origin; None = identity). Returns (mesh | None, closed source).
    The geometry is meshed after a translation to the origin (exact for every surface type: see finish()); xform
    is applied to the mesh, which is exact for every affine xform, unlike Brep.Transform, which deforms non-NURBS
    surfaces (RevSurface spheres/cylinders, arc trims) wrongly under non-uniform scale or shear. tol is divided by
    xform's stretch so that it holds after the mapping."""
    c = geo.GetBoundingBox(False).Center
    xform = (rg.Transform.Identity if xform is None else xform) * translation(c)
    k = stretch(xform)
    if not k > 0:
        return None, False                        # degenerate transform
    if isinstance(geo, rg.Mesh):
        m = geo.DuplicateMesh()
        m.Transform(translation(c, -1.0))
        solid = m.IsClosed
    else:
        b = to_brep(geo)
        if b is not None:
            b = b.DuplicateBrep()
            if not b.Transform(translation(c, -1.0)):
                raise RuntimeError("Brep.Translate failed")
            m, solid = join(rg.Mesh.CreateFromBrep(b, meshing_parameters(tol / k)) or []), b.IsSolid
        elif isinstance(geo, rg.SubD):            # SubD that does not convert to a Brep: limit-surface mesh
            m, solid = rg.Mesh.CreateFromSubD(geo, 4), True
            if m is not None:
                m.Transform(translation(c, -1.0))
        else:
            return None, False
    if m is None or m.Faces.Count == 0:
        return None, solid
    if not m.Transform(xform):
        raise RuntimeError("Mesh.Transform failed")
    if xform.Determinant < 0:
        m.Flip(True, True, True)                  # a reflection turns the mesh inside out
    return finish(m), solid


def exportable(g):
    return isinstance(g, EXPORTED) and not isinstance(g, rg.ClippingPlaneSurface)


EXPORTED = (rg.Brep, rg.Extrusion, rg.Surface, rg.SubD, rg.Mesh, rg.InstanceReferenceGeometry)


class Exporter(object):
    def __init__(self, doc, opts):
        self.doc = doc
        self.include_hidden = bool(opts.get("include_hidden"))
        self.scale = unit_scale(doc)
        self.tol_m = float(opts.get("tol_m") or 0.001)
        self.tol = self.tol_m / self.scale       # model units
        names = opts.get("classes")
        self.vocab = None if names is None else {norm(n): n for n in names}
        self.skipped = {}
        self.warnings = []
        self.failed = []

    # -- object filters / tags
    def skip(self, why):
        self.skipped[why] = self.skipped.get(why, 0) + 1

    def layer(self, obj):
        return self.doc.Layers.FindIndex(obj.Attributes.LayerIndex)

    def layer_visible(self, lay):
        seen = 0
        while lay is not None and seen < 100:
            if not lay.IsVisible:
                return False
            if lay.ParentLayerId == System.Guid.Empty:
                return True
            lay = self.doc.Layers.FindId(lay.ParentLayerId)
            seen += 1
        return True

    def visible(self, obj):
        if obj.IsHidden or not obj.Attributes.Visible:
            return False
        return self.layer_visible(self.layer(obj))

    @staticmethod
    def tag(obj, key):
        v = obj.Attributes.GetUserString(key)
        if v is None or not v.strip():
            try:
                v = obj.Geometry.GetUserString(key)
            except Exception:
                v = None
        return v.strip() if v is not None and v.strip() else None

    def classify(self, obj, lay):
        """-> (class | None, class_source, raw tag or None)."""
        for key in CLASS_KEYS:
            raw = self.tag(obj, key)
            if raw is None:
                continue
            if self.vocab is None:
                return raw, key, raw
            name = self.vocab.get(norm(raw))
            if name is None:
                return None, "invalid:" + key, raw
            return name, key, raw
        if self.vocab is not None and lay is not None:
            name = self.vocab.get(norm(lay.Name))
            if name is not None:
                return name, "layer", lay.Name
        return None, "none", None

    # -- geometry
    def instance_meshes(self, iref, xform, depth, out):
        """Collect the meshes of a block instance's nested objects (recursively), mapped by xform (definition ->
        component frame). Returns (all nested sources closed, number of nested surface objects)."""
        idef = self.doc.InstanceDefinitions.FindId(iref.ParentIdefId)
        if idef is None or depth > MAX_DEPTH:
            self.warnings.append("block instance: missing definition or nesting deeper than %d" % MAX_DEPTH)
            return False, 0
        solid, n = True, 0
        for o in idef.GetObjects():
            g = o.Geometry
            if not exportable(g) or (not self.include_hidden and not self.visible(o)):
                continue
            if isinstance(g, rg.InstanceReferenceGeometry):
                s, k = self.instance_meshes(g, xform * g.Xform, depth + 1, out)
                solid, n = solid and s, n + k
                continue
            n += 1
            m, s = geometry_mesh(g, self.tol, xform)
            if m is None:
                self.warnings.append("block %r: nested %s could not be meshed" % (idef.Name, type(g).__name__))
                solid = False
            else:
                out.append(m)
                solid = solid and s
        return solid, n

    def mesh_object(self, obj):
        """-> (mesh | None, frame origin, closed source, number of surface objects in it). The mesh is in the
        component frame = world (model units) translated by -origin, the centre of the object's bounding box, so that
        welding and closedness are computed near the origin (finish()); obj_text adds the origin back."""
        g = obj.Geometry
        bb, iref = g.GetBoundingBox(False), isinstance(g, rg.InstanceReferenceGeometry)
        c = bb.Center if bb.IsValid else rg.Point3d(g.Xform.M03, g.Xform.M13, g.Xform.M23) if iref else rg.Point3d.Origin
        if iref:
            parts = []
            solid, n = self.instance_meshes(g, translation(c, -1.0) * g.Xform, 0, parts)
            return (finish(join(parts)) if parts else None), c, solid, n
        m, solid = geometry_mesh(g, self.tol, translation(c, -1.0))
        return m, c, solid, 1

    def objects(self):
        s = Rhino.DocObjects.ObjectEnumeratorSettings()
        s.NormalObjects = s.LockedObjects = s.HiddenObjects = s.ReferenceObjects = True
        s.ActiveObjects = True
        s.DeletedObjects = s.IncludeLights = s.IncludeGrips = s.IncludePhantoms = s.IdefObjects = False
        # the enumerator yields the newest object first; components follow the object table's creation/read order
        return sorted(self.doc.Objects.GetObjectList(s), key=lambda o: o.RuntimeSerialNumber)

    # -- main
    def run(self, out_dir):
        if not os.path.isdir(out_dir):
            os.makedirs(out_dir)
        comps, chunks, off = [], [], 0
        for obj in self.objects():
            g = obj.Geometry
            if not exportable(g):
                self.skip(type(g).__name__ if g is not None else "None")
                continue
            if obj.Attributes.Space == Rhino.DocObjects.ActiveSpace.PageSpace:
                self.skip("page space")
                continue
            if not self.include_hidden and not self.visible(obj):
                self.skip("hidden")
                continue
            lay = self.layer(obj)
            try:
                m, origin, solid, n = self.mesh_object(obj)
            except Exception as e:  # noqa -- one bad object must not lose the whole export
                m, origin, solid, n = None, None, False, 1
                self.warnings.append("%s: %s: %s" % (obj.Id, type(e).__name__, e))
            if m is None and n == 0:
                self.skip("block without surfaces")
                continue
            if m is None:
                self.failed.append({"source_id": str(obj.Id), "name": obj.Attributes.Name,
                                    "type": type(g).__name__})
                continue
            cid = "c%05d" % (len(comps) + 1)
            cls, src, raw = self.classify(obj, lay)
            if src.startswith("invalid:"):
                self.warnings.append("%s (%s): class %r is not in the class specification -> null"
                                     % (cid, obj.Attributes.Name or obj.Id, raw))
            e = {"id": cid, "name": obj.Attributes.Name or str(obj.Id), "class": cls, "class_source": src,
                 "ifc_entity": self.tag(obj, IFC_KEY), "source_id": str(obj.Id),
                 "layer": lay.FullPath if lay is not None else None,
                 "rhino_type": "BlockInstance" if isinstance(g, rg.InstanceReferenceGeometry) else type(g).__name__,
                 "closed": bool(m.IsClosed), "manifold": bool(m.IsManifold(True)[0]), "solid_source": bool(solid),
                 "triangles": m.Faces.Count, "vertices": m.Vertices.Count}
            if src.startswith("invalid:"):
                e["class_raw"] = raw
            if solid and not m.IsClosed:
                self.warnings.append("%s (%s): closed source gave an open mesh" % (cid, e["name"]))
            comps.append(e)
            chunks.append(obj_text(cid, m, origin, self.scale, off))
            off += m.Vertices.Count
        geo_p = os.path.join(out_dir, "geometry.obj")
        write_atomic(geo_p, "# scan2bim submission geometry (Rhino exporter): metres, Z up\n" + "".join(chunks))
        ver = Rhino.RhinoApp.Version
        man = {"format": "scan2bim-submission", "version": 1, "software": "Rhino %d.%d" % (ver.Major, ver.Minor),
               "exporter": OPTS.get("exporter") or "tools/rh.py export", "units": "m",
               "geometry": "geometry.obj", "components": comps,
               "export": {"rhino_version": str(ver), "document": self.doc.Path or self.doc.Name or None,
                          "model_units": str(self.doc.ModelUnitSystem), "metres_per_unit": self.scale,
                          "mesh_tolerance_m": self.tol_m, "include_hidden": self.include_hidden,
                          "class_vocabulary": self.vocab is not None, "skipped": self.skipped,
                          "failed": self.failed, "warnings": self.warnings}}
        write_atomic(os.path.join(out_dir, "submission.json"), json.dumps(man, indent=1, ensure_ascii=False))
        src = {}
        for c in comps:
            src[c["class_source"]] = src.get(c["class_source"], 0) + 1
        return {"components": len(comps), "triangles": sum(c["triangles"] for c in comps),
                "open": sum(1 for c in comps if not c["closed"]),
                "solid_but_open": sum(1 for c in comps if c["solid_source"] and not c["closed"]),
                "class_sources": src, "skipped": self.skipped, "failed": len(self.failed),
                "warnings": len(self.warnings), "model_units": str(self.doc.ModelUnitSystem),
                "metres_per_unit": self.scale}


def obj_text(cid, mesh, origin, scale, off):
    """OBJ block for one component: vertices (double precision, + origin of the component frame) scaled to metres,
    1-based global indices."""
    pts = mesh.Vertices.ToPoint3dArray()
    x, y, z = origin.X, origin.Y, origin.Z
    lines = ["o %s\n" % cid]
    lines += ["v %.6f %.6f %.6f\n" % ((p.X + x) * scale, (p.Y + y) * scale, (p.Z + z) * scale) for p in pts]
    fi = list(mesh.Faces.ToIntArray(True))
    o = off + 1
    lines += ["f %d %d %d\n" % (fi[i] + o, fi[i + 1] + o, fi[i + 2] + o) for i in range(0, len(fi), 3)]
    return "".join(lines)


def write_atomic(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, path)


def export(opts):
    out = opts.get("out_dir")
    if not out:
        raise ValueError("OPTS['out_dir'] is required")
    res = Exporter(sc.doc, opts).run(os.path.abspath(out))
    print("scan2bim export: %d components, %d triangles, %d open (%d from closed sources), %d failed, "
          "units %s (x%g -> m), skipped %s" % (res["components"], res["triangles"], res["open"],
                                               res["solid_but_open"], res["failed"], res["model_units"],
                                               res["metres_per_unit"], res["skipped"]))
    return res


RESULT = export(OPTS) if OPTS else None
