# -*- coding: utf-8 -*-
"""Job context, model builder and document helpers (runs inside Rhino 8 CPython 3.9)."""
import datetime
import fnmatch
import inspect
import json
import os
import re
import sys
import time
from collections import OrderedDict

import System
import System.Drawing as SD
import Rhino
import Rhino.Geometry as rg
import scriptcontext as sc

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))

# Distinct, saturated colours that read well on Rhino's grey viewport background.
PALETTE = [
    (31, 119, 180), (255, 127, 14), (44, 160, 44), (214, 39, 40), (148, 103, 189),
    (140, 86, 75), (227, 119, 194), (188, 189, 34), (23, 190, 207), (255, 187, 120),
    (152, 223, 138), (174, 199, 232),
]

TAG_SCRIPT = "rhx.script"
TAG_PART = "rhx.part"
TAG_RUN = "rhx.run"
TAG_OID = "rhx.oid"      # == the object's own Id; Copy/Paste/Array keep user text but get new Ids
TAG_IDX = "rhx.idx"      # item index within its part
TAG_LAYER = "rhx.layer"  # layer user text: "1" on layers rhx created
TAG_CLASS = "rhx.class"  # semantic class of the component (from the task's class specification)

# The live context is kept in scriptcontext.sticky, not in a module global: every job
# re-imports rhx, and objects left in the persistent exec namespace by an earlier cell
# (e.g. `from rhx import add`) must still route to the job that is running now.
STICKY_CTX = "rhx.current_ctx"
STICKY_NEW_FLOOR = "rhx.last_serial0"


# --------------------------------------------------------------------------- context

class Ctx(object):
    """State of one job (one rh.py call): output dir, capture options, report."""

    def __init__(self, job):
        self.job = job
        self.id = job.get("id") or "job"
        self.kind = job.get("kind", "manual")
        self.manual = bool(job.get("manual"))
        self.out_dir = job["out_dir"]
        if not os.path.isdir(self.out_dir):
            os.makedirs(self.out_dir)
        self.capture_opts = dict(job.get("capture") or {})
        self.params_override = dict(job.get("params") or {})
        self.params_raw = dict(job.get("params_raw") or {})
        self.options = dict(job.get("options") or {})
        self.report = OrderedDict([
            ("id", self.id), ("kind", self.kind), ("status", None), ("checks", []),
            ("warnings", []), ("notes", []), ("metrics", {}), ("custom_metrics", OrderedDict()),
            ("shots", []), ("sheet", None), ("timing", OrderedDict()),
        ])
        self.serial0 = max_serial()
        if self.kind in ("run", "exec", "cmd", "manual"):
            sc.sticky[STICKY_NEW_FLOOR] = self.serial0
        self.models = []
        self.captured = False
        self.closed = False

    @classmethod
    def manual_ctx(cls, name="manual"):
        ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        jid = "%s_%s" % (ts, name)
        return cls({"id": jid, "kind": "manual", "manual": True,
                    "out_dir": os.path.join(PROJECT_ROOT, "runs", jid), "capture": {}})

    @property
    def new_floor(self):
        """Serial number above which objects count as 'new': this job's start for modelling jobs,
        otherwise the start of the most recent run/exec/cmd job."""
        if self.kind in ("run", "exec", "cmd", "manual"):
            return self.serial0
        return sc.sticky.get(STICKY_NEW_FLOOR, self.serial0)

    def ensure_open(self):
        if self.closed:
            raise RuntimeError("stale rhx object from an earlier job/cell (its job already finished) -- "
                               "create it again in this cell, e.g. v = rhx.Validator()")

    def warn(self, msg):
        msg = str(msg)
        if msg not in self.report["warnings"]:
            self.report["warnings"].append(msg)

    def note(self, msg):
        self.report["notes"].append(str(msg))


def current(create=True):
    """Active job context. Outside rh.py (e.g. Rhino's script editor) a manual one is created."""
    ctx = sc.sticky.get(STICKY_CTX)
    if ctx is not None and getattr(ctx, "closed", False):
        ctx = None
    if ctx is None and create:
        ctx = Ctx.manual_ctx()
        sc.sticky[STICKY_CTX] = ctx
    return ctx


def _set_current(ctx):
    if ctx is None:
        old = sc.sticky.get(STICKY_CTX)
        if old is not None:
            old.closed = True
        sc.sticky[STICKY_CTX] = None
    else:
        sc.sticky[STICKY_CTX] = ctx


def note(msg):
    current().note(msg)


def warn(msg):
    current().warn(msg)


def metric(name, value):
    current().report["custom_metrics"][str(name)] = _jsonable(value)


# --------------------------------------------------------------------------- objects

def _enum_settings(include_hidden=True):
    s = Rhino.DocObjects.ObjectEnumeratorSettings()
    s.HiddenObjects = include_hidden
    s.LockedObjects = True
    s.DeletedObjects = False
    s.NormalObjects = True
    s.ActiveObjects = True
    s.ReferenceObjects = True
    s.IncludeLights = False
    s.IncludeGrips = False
    return s


def all_objects(include_hidden=True):
    return list(sc.doc.Objects.GetObjectList(_enum_settings(include_hidden)))


def max_serial():
    m = 0
    for o in all_objects():
        if o.RuntimeSerialNumber > m:
            m = o.RuntimeSerialNumber
    return m


def new_objects(ctx=None):
    """Objects created (or replaced) since the current job started."""
    ctx = ctx or current()
    return [o for o in all_objects() if o.RuntimeSerialNumber > ctx.serial0]


def owned(o):
    """True for objects rhx created itself (not the user's copies of them, not user objects)."""
    if not o.Attributes.GetUserString(TAG_SCRIPT):
        return False
    oid = o.Attributes.GetUserString(TAG_OID)
    return oid is None or oid == str(o.Id)   # None: object from an rhx version without ownership ids


def _layer_path(obj):
    try:
        return sc.doc.Layers[obj.Attributes.LayerIndex].FullPath
    except Exception:
        return ""


_INDEXED = re.compile(r"^(.*)\[(\d+)\]$")


def _glob(pat):
    """fnmatch pattern, case-insensitive; a literal '[12]' item index is matched literally."""
    return re.sub(r"\[(\d+)\]", r"[[]\1]", pat.lower())


def find(spec="all", include_hidden=False):
    """Resolve an object spec to RhinoObjects.

    spec: "all" | "new" | "sel" | "part:<glob>[<i>]" | "layer:<glob>" | "name:<glob>" |
          "script:<glob>" | "type:<brep|extrusion|mesh|curve|point|subd|...>" | "id:<guid prefix>"
          or a list of those (union). Globs use fnmatch (case-insensitive).
    part:/script: only match objects rhx created (never untagged user objects or user copies).
    "new" = objects created since the start of this job if it is run/exec/cmd, otherwise since
    the start of the most recent run/exec/cmd job.
    """
    if spec is None:
        spec = "all"
    if isinstance(spec, (list, tuple)):
        seen, out = set(), []
        for s in spec:
            for o in find(s, include_hidden):
                if str(o.Id) not in seen:
                    seen.add(str(o.Id))
                    out.append(o)
        return out
    return sorted(_find_one(str(spec).strip(), include_hidden), key=_order_key)


def _order_key(o):
    """Stable, readable order: by script, part, item index; untagged objects last."""
    a = o.Attributes
    try:
        idx = int(a.GetUserString(TAG_IDX) or 0)
    except ValueError:
        idx = 0
    tagged = 0 if a.GetUserString(TAG_SCRIPT) else 1
    return (tagged, a.GetUserString(TAG_SCRIPT) or "", a.GetUserString(TAG_PART) or "", idx)


def _find_one(spec, include_hidden):
    objs = all_objects(include_hidden=include_hidden)
    objs = [o for o in objs if o.ObjectType != Rhino.DocObjects.ObjectType.ClipPlane]
    if spec == "all":
        return objs
    if spec == "new":
        floor = current().new_floor
        return [o for o in objs if o.RuntimeSerialNumber > floor]
    if spec == "sel":
        return [o for o in objs if o.IsSelected(False)]
    if ":" not in spec:
        raise ValueError("bad object spec %r (use all/new/sel/part:/layer:/name:/script:/type:/id:)" % spec)
    key, pat = spec.split(":", 1)
    key, pat = key.strip().lower(), pat.strip()
    if not pat:
        raise ValueError("empty pattern in object spec %r (an empty shell variable?)" % spec)
    gp = _glob(pat)

    def m(v):
        return bool(v) and fnmatch.fnmatch(v.lower(), gp)

    if key == "part":
        mi = _INDEXED.match(pat)
        if mi:
            ppat, idx = _glob(mi.group(1)), mi.group(2)
            return [o for o in objs if owned(o) and fnmatch.fnmatch((o.Attributes.GetUserString(TAG_PART) or "").lower(), ppat)
                    and o.Attributes.GetUserString(TAG_IDX) == idx]
        return [o for o in objs if owned(o) and m(o.Attributes.GetUserString(TAG_PART))]
    if key == "script":
        return [o for o in objs if owned(o) and m(o.Attributes.GetUserString(TAG_SCRIPT))]
    if key == "name":
        return [o for o in objs if m(o.Attributes.Name)]
    if key == "layer":
        return [o for o in objs if m(_layer_path(o)) or m(_layer_path(o).split("::")[-1])]
    if key == "type":
        return [o for o in objs if m(o.ObjectType.ToString()) or m(o.Geometry.GetType().Name)]
    if key == "id":
        if len(pat) < 6:
            raise ValueError("id: needs at least 6 characters of the GUID (got %r)" % pat)
        return [o for o in objs if str(o.Id).lower().startswith(pat.lower())]
    raise ValueError("unknown object spec key %r" % key)


def clear(spec, include_user=False):
    """Delete objects matched by spec (hidden/locked included). Refuses when the spec matches
    objects rhx did not create, unless include_user=True. Returns (deleted, user_objects)."""
    objs = find(spec, include_hidden=True)
    user = [o for o in objs if not owned(o)]
    if user and not include_user:
        raise ValueError("spec %r matches %d object(s) that rhx did not create (the user's work); "
                         "refusing. Only if the user asked for this: pass --include-user."
                         % (spec, len(user)))
    n = 0
    for o in objs:
        if sc.doc.Objects.Delete(o, True, True):
            n += 1
    return n, len(user)


def delete_tagged(script):
    """Delete the objects a script created earlier (ownership-checked). Returns (deleted, kept_copies)."""
    n = kept = 0
    for o in all_objects(include_hidden=True):
        if o.Attributes.GetUserString(TAG_SCRIPT) == script:
            if owned(o):
                if sc.doc.Objects.Delete(o, True, True):
                    n += 1
            else:
                kept += 1
    return n, kept


def has_user_objects():
    return any(not owned(o) for o in all_objects(include_hidden=True)
               if o.ObjectType != Rhino.DocObjects.ObjectType.ClipPlane)


# --------------------------------------------------------------------------- layers

def _color(c):
    if c is None:
        return None
    if isinstance(c, SD.Color):
        return c
    if isinstance(c, str):
        c = c.strip()
        if c.startswith("#") and len(c) == 7:
            return SD.Color.FromArgb(int(c[1:3], 16), int(c[3:5], 16), int(c[5:7], 16))
        return SD.Color.FromName(c)
    return SD.Color.FromArgb(int(c[0]), int(c[1]), int(c[2]))


def is_rhx_layer(lay):
    try:
        return lay.GetUserString(TAG_LAYER) == "1"
    except Exception:
        return False


def _pick_color(layer_path):
    """First palette colour not already used by sibling layers (same root) or other rhx layers."""
    root = layer_path.strip(":").split("::")[0]
    used = set()
    for lay in sc.doc.Layers:
        if lay.IsDeleted:
            continue
        if lay.FullPath.startswith(root + "::") or is_rhx_layer(lay):
            used.add(lay.Color.ToArgb())
    for c in PALETTE:
        if SD.Color.FromArgb(*c).ToArgb() not in used:
            return c
    for k in range(len(used), len(used) + 400):      # palette exhausted: golden-ratio hues
        c = _hsv((k * 0.618034) % 1.0, 0.55 + 0.3 * (k % 2), 0.92 - 0.25 * ((k // 2) % 2))
        if SD.Color.FromArgb(*c).ToArgb() not in used:
            return c
    return PALETTE[len(used) % len(PALETTE)]


def _hsv(h, s, v):
    import colorsys
    r, g, b = colorsys.hsv_to_rgb(h, s, v)
    return (int(r * 255), int(g * 255), int(b * 255))


def ensure_layer(path, color=None):
    """Ensure layer 'A::B::C' exists (parents created as needed, stamped as rhx layers).
    Sets the colour if given. Returns the layer index."""
    path = path.strip(":")
    idx = sc.doc.Layers.FindByFullPath(path, -1)
    col = _color(color)
    if idx >= 0:
        if col is not None:
            lay = sc.doc.Layers[idx]
            if lay.Color.ToArgb() != col.ToArgb():
                lay.Color = col
                lay.CommitChanges()
        return idx
    parent_id = System.Guid.Empty
    parts = path.split("::")
    for i in range(len(parts)):
        sub = "::".join(parts[:i + 1])
        j = sc.doc.Layers.FindByFullPath(sub, -1)
        if j < 0:
            lay = Rhino.DocObjects.Layer()
            lay.Name = parts[i]
            lay.SetUserString(TAG_LAYER, "1")
            if parent_id != System.Guid.Empty:
                lay.ParentLayerId = parent_id
            if i == len(parts) - 1 and col is not None:
                lay.Color = col
            j = sc.doc.Layers.Add(lay)
            if j < 0:
                raise RuntimeError("could not create layer %r (invalid name?)" % sub)
        parent_id = sc.doc.Layers[j].Id
    return sc.doc.Layers.FindByFullPath(path, -1)


layer = ensure_layer


# --------------------------------------------------------------------------- geometry

def to_geometry(g):
    """Coerce RhinoCommon value types (Box, Sphere, Line, Point3d, ...) to GeometryBase."""
    if isinstance(g, rg.GeometryBase):
        return g
    if isinstance(g, rg.Point3d):
        return rg.Point(g)
    if isinstance(g, rg.Line):
        return rg.LineCurve(g)
    if isinstance(g, rg.Polyline):
        return rg.PolylineCurve(g)
    if isinstance(g, (rg.Circle, rg.Arc)):
        return rg.ArcCurve(g)
    if isinstance(g, (rg.Ellipse, rg.Rectangle3d)):
        return g.ToNurbsCurve()
    if isinstance(g, (rg.Box, rg.BoundingBox)):
        return g.ToBrep()
    if isinstance(g, rg.Sphere):
        return g.ToBrep()
    if isinstance(g, rg.Cylinder):
        return g.ToBrep(True, True)
    if isinstance(g, rg.Cone):
        return g.ToBrep(True)
    if isinstance(g, rg.Torus):
        return rg.Brep.CreateFromSurface(g.ToRevSurface())
    raise TypeError("cannot add %s to the document (expected RhinoCommon geometry)" % type(g).__name__)


_VALUE_TYPES = (rg.Point3d, rg.Line, rg.Polyline, rg.Circle, rg.Arc, rg.Ellipse, rg.Rectangle3d,
                rg.Box, rg.BoundingBox, rg.Sphere, rg.Cylinder, rg.Cone, rg.Torus)


def _flatten(g):
    if g is None:
        return [None]
    if isinstance(g, (rg.GeometryBase, str)) or isinstance(g, _VALUE_TYPES):
        return [g]
    if hasattr(g, "__iter__"):   # list / tuple / .NET array (Brep[]) / generator
        out = []
        for x in g:
            out.extend(_flatten(x))
        return out
    return [g]


def _next_index(script, part):
    n = 0
    for o in all_objects(include_hidden=True):
        a = o.Attributes
        if a.GetUserString(TAG_SCRIPT) == script and a.GetUserString(TAG_PART) == part and owned(o):
            try:
                n = max(n, int(a.GetUserString(TAG_IDX) or -1) + 1)
            except ValueError:
                pass
    return n


def add(geometry, part=None, layer=None, color=None, name=None, script=None, obj_color=None, ctx=None,
        semantic=None, _model=None, _start_index=None):
    """Add geometry (or a list of it) to the doc, tagged so rhx can find/clear it.

    layer: layer path (default '<script>::<part>'); color: layer colour (r,g,b) / '#rrggbb' /
    name; obj_color: per-object colour override. Script defaults to 'cells' outside model().
    semantic: class name from the task's class specification, stored as user text 'rhx.class'.
    Objects are named '<part>[i]' (i = index within the part) unless name= is given.
    Raises immediately if anything is None -- RhinoCommon signals failure by returning
    None/empty arrays, and catching that at the add site gives a precise traceback.
    Returns [(geometry, snapshot, guid)]: snapshot is an independent copy of what went into
    the document (later mutation of `geometry` by the caller does not affect it).
    """
    ctx = ctx or current()
    ctx.ensure_open()
    items = _flatten(geometry)
    if not items or any(x is None for x in items):
        raise ValueError("add(part=%r): got None/empty geometry %r -- a RhinoCommon call upstream "
                         "probably failed (returned None or an empty array)" % (part, geometry))
    if semantic is not None and (not isinstance(semantic, str) or not semantic.strip()):
        raise ValueError("add(part=%r): semantic= must be a non-empty class name, got %r" % (part, semantic))
    script = script or (_model.name if _model else "cells")
    part = part or "geometry"
    layer_path = layer if layer is not None else "%s::%s" % (script, part)
    lay_exists = sc.doc.Layers.FindByFullPath(layer_path.strip(":"), -1) >= 0
    if color is None and not lay_exists:
        color = _pick_color(layer_path)
    li = ensure_layer(layer_path, color)
    start = _next_index(script, part) if _start_index is None else _start_index
    out = []
    for i, g in enumerate(items):
        g = to_geometry(g)
        ok, log = g.IsValidWithLog()
        if not ok:
            ctx.warn("part %r item %d is INVALID geometry: %s" % (part, start + i, (log or "").strip()[:300]))
        attr = Rhino.DocObjects.ObjectAttributes()
        attr.LayerIndex = li
        attr.Name = name if name else "%s[%d]" % (part, start + i)
        attr.ObjectId = System.Guid.NewGuid()
        attr.SetUserString(TAG_SCRIPT, script)
        attr.SetUserString(TAG_PART, part)
        attr.SetUserString(TAG_RUN, ctx.id)
        attr.SetUserString(TAG_IDX, str(start + i))
        attr.SetUserString(TAG_OID, str(attr.ObjectId))
        if semantic is not None:
            attr.SetUserString(TAG_CLASS, semantic.strip())
        if obj_color is not None:
            attr.ColorSource = Rhino.DocObjects.ObjectColorSource.ColorFromObject
            attr.ObjectColor = _color(obj_color)
        gid = sc.doc.Objects.Add(g, attr)
        if gid == System.Guid.Empty:
            raise RuntimeError("document refused geometry for part %r item %d (%s, valid=%s)"
                               % (part, start + i, type(g).__name__, ok))
        if gid != attr.ObjectId:      # Rhino assigned a different id: keep the ownership tag truthful
            obj = sc.doc.Objects.FindId(gid)
            a2 = obj.Attributes.Duplicate()
            a2.SetUserString(TAG_OID, str(gid))
            sc.doc.Objects.ModifyAttributes(obj, a2, True)
        out.append((g, g.Duplicate(), gid))
    return out


# --------------------------------------------------------------------------- model

class Model(object):
    """Builder handed to build(p, m). Collects parts -> geometry and adds them to the doc."""

    def __init__(self, ctx, name, params):
        self.ctx = ctx
        self.name = name
        self.p = params
        self.parts = OrderedDict()   # part -> [snapshot geometry, exactly as added to the doc]
        self.ids = OrderedDict()     # part -> [Guid]
        self.labels = []             # (text, point)
        self.open_ok = set()         # parts intentionally open (surfaces): no open-brep warning
        self.semantics = OrderedDict()   # part -> [semantic class or None], parallel to self.parts
        self.classes = None          # class vocabulary from model(classes=...), None = not declared
        self.tol = sc.doc.ModelAbsoluteTolerance
        self.angle_tol = sc.doc.ModelAngleToleranceRadians
        self.units = sc.doc.ModelUnitSystem.ToString()

    def add(self, part, geometry, layer=None, color=None, name=None, obj_color=None, open_ok=False,
            semantic=None):
        """Add geometry under a part name; the same part can be added to repeatedly.
        layer: explicit layer path (default '<model>::<part>'); color: layer colour (r,g,b)/'#hex'.
        open_ok=True: the part is intentionally an open surface (no open-brep warning).
        semantic: class name from the task's class specification (model(classes=...)), applied to
        every item added in this call.
        Validation uses a snapshot taken here, so mutating `geometry` afterwards (e.g. translate and
        add again) is safe. Returns the geometry passed in (converted to GeometryBase)."""
        if open_ok:
            self.open_ok.add(part)
        if layer is None:
            layer = "%s::%s" % (self.name, part)
        res = add(geometry, part=part, layer=layer, color=color, name=name, script=self.name,
                  obj_color=obj_color, ctx=self.ctx, semantic=semantic, _model=self,
                  _start_index=len(self.parts.get(part, [])))
        self.parts.setdefault(part, []).extend([s for _, s, _ in res])
        self.ids.setdefault(part, []).extend([i for _, _, i in res])
        self.semantics.setdefault(part, []).extend([semantic.strip() if semantic else None] * len(res))
        geoms = [g for g, _, _ in res]
        return geoms[0] if len(geoms) == 1 else geoms

    def label(self, text, point, color=None):
        """TextDot annotation (visible in screenshots; excluded from checks/metrics/header bbox)."""
        pt = point if isinstance(point, rg.Point3d) else rg.Point3d(*point)
        dot = rg.TextDot(str(text), pt)
        add(dot, part="_labels", layer="%s::_labels" % self.name, color=color or (40, 40, 40),
            script=self.name, ctx=self.ctx, _model=self, _start_index=len(self.labels))
        self.labels.append((str(text), pt))

    def get(self, part):
        """Geometry list for a part name (or fnmatch glob) -- the snapshots that are in the doc."""
        if part in self.parts:
            return list(self.parts[part])
        out = []
        for k, v in self.parts.items():
            if fnmatch.fnmatch(k, part):
                out.extend(v)
        return out

    def note(self, msg):
        self.ctx.note(msg)

    def metric(self, name, value):
        self.ctx.report["custom_metrics"][str(name)] = _jsonable(value)

    def components(self):
        """[(object_name, part, index, guid, semantic)] for every item except labels: the
        component manifest written to result.json."""
        out = []
        for part, gs in self.parts.items():
            if part == "_labels":
                continue
            ids = self.ids.get(part, [])
            sem = self.semantics.get(part, [])
            for i in range(len(gs)):
                out.append(("%s[%d]" % (part, i), part, i, ids[i] if i < len(ids) else None,
                            sem[i] if i < len(sem) else None))
        return out

    def object_ids(self):
        out = []
        for v in self.ids.values():
            out.extend(v)
        return out


def _script_name(ctx, depth=2):
    script = ctx.job.get("script")
    if script:
        return os.path.splitext(os.path.basename(script))[0]
    try:
        fn = inspect.stack()[depth].filename
        if fn and not fn.startswith("<"):
            return os.path.splitext(os.path.basename(fn.replace("file:///", "")))[0]
    except Exception:
        pass
    return "model"


def load_classes(spec, ctx=None):
    """Class vocabulary -> ordered list of class names.

    spec: list of names; list of {"name": ...} dicts; {"classes": [...], ...} (other keys such as
    "ignore" are allowed and ignored here); or a path to a JSON file holding one of those.
    Relative paths are tried against the model script's folder, then the project root."""
    src = spec
    if isinstance(spec, str):
        cands = [spec] if os.path.isabs(spec) else []
        script = ctx.job.get("script") if ctx is not None else None
        if not cands:
            if script:
                cands.append(os.path.join(os.path.dirname(os.path.abspath(script)), spec))
            cands.append(os.path.join(PROJECT_ROOT, spec))
        path = next((c for c in cands if os.path.isfile(c)), None)
        if path is None:
            raise ValueError("classes=%r: file not found (tried %s)" % (spec, ", ".join(cands)))
        with open(path, encoding="utf-8-sig") as f:
            src = json.load(f)
    if isinstance(src, dict):
        if "classes" not in src:
            raise ValueError("class specification has no 'classes' key (keys: %s)" % list(src.keys()))
        src = src["classes"]
    if not isinstance(src, (list, tuple)) or not src:
        raise ValueError("class specification must be a non-empty list, got %r" % (src,))
    names = []
    for c in src:
        n = c.get("name") if isinstance(c, dict) else c
        if not isinstance(n, str) or not n.strip():
            raise ValueError("class entry without a name: %r" % (c,))
        if n.strip() not in names:
            names.append(n.strip())
    return names


def _parse_raw(name, default, s):
    """Parse a --set value (always a string from the CLI) according to the default's type."""
    if isinstance(default, str):
        return s
    if isinstance(default, bool):
        lv = s.strip().lower()
        if lv in ("1", "true", "yes", "on"):
            return True
        if lv in ("0", "false", "no", "off"):
            return False
        raise ValueError("param %r expects bool, got %r" % (name, s))
    if isinstance(default, int):
        f = float(s)
        if not f.is_integer():
            raise ValueError("param %r expects int, got %r" % (name, s))
        return int(f)
    if isinstance(default, float):
        return float(s)
    try:
        v = json.loads(s)
    except ValueError:
        if isinstance(default, (list, tuple, dict)):
            raise ValueError("param %r expects JSON %s, got %r" % (name, type(default).__name__, s))
        return s
    return _coerce(name, default, v)


def _coerce(name, default, v):
    """Coerce a typed override (from --params JSON) to the default's type."""
    if isinstance(default, bool):
        if isinstance(v, str):
            return _parse_raw(name, default, v)
        return bool(v)
    if isinstance(default, int):
        if isinstance(v, str):
            return _parse_raw(name, default, v)
        if isinstance(v, float):
            if not v.is_integer():
                raise ValueError("param %r expects int, got %r" % (name, v))
            v = int(v)
        return v
    if isinstance(default, float):
        return float(v)
    if isinstance(default, str) and not isinstance(v, str):
        return json.dumps(v) if v is None or isinstance(v, bool) else str(v)
    if isinstance(default, (list, tuple)) and isinstance(v, str):
        return json.loads(v)
    return v


def merge_params(defaults, overrides, raw=None):
    p = OrderedDict(defaults)
    raw = raw or {}
    unknown = [k for k in list(overrides) + list(raw) if k not in p]
    if unknown:
        raise KeyError("unknown param(s) %s -- valid params: %s" % (unknown, list(p.keys())))
    for k, v in overrides.items():
        p[k] = _coerce(k, p[k], v)
    for k, s in raw.items():
        p[k] = _parse_raw(k, defaults[k], s)
    return p


UNIT_ALIASES = {
    "mm": "Millimeters", "millimeter": "Millimeters", "millimeters": "Millimeters", "millimetre": "Millimeters",
    "millimetres": "Millimeters", "cm": "Centimeters", "centimeter": "Centimeters", "centimeters": "Centimeters",
    "centimetre": "Centimeters", "centimetres": "Centimeters", "m": "Meters", "meter": "Meters",
    "meters": "Meters", "metre": "Meters", "metres": "Meters", "km": "Kilometers", "in": "Inches",
    "inch": "Inches", "inches": "Inches", "ft": "Feet", "foot": "Feet", "feet": "Feet",
}


def unit_system(units):
    """'m' / 'mm' / 'Meters' / 'metres' ... -> (Rhino.UnitSystem member, canonical name); case-insensitive."""
    key = str(units).strip()
    name = UNIT_ALIASES.get(key.lower())
    if name is None:
        for n in dir(Rhino.UnitSystem):
            if not n.startswith("_") and n.lower() == key.lower():
                name = n
                break
    target = getattr(Rhino.UnitSystem, name, None) if name else None
    if target is None:
        raise ValueError("unknown units %r (use m, cm, mm, in, ft, or a Rhino name such as Meters)" % units)
    return target, name


def _set_units(units, ctx):
    """Declared model units vs document units. Relabels (no scaling) only an empty or rhx-only
    document; refuses when the user's own objects would be silently rescaled."""
    if not units:
        return
    target, units = unit_system(units)
    if sc.doc.ModelUnitSystem == target:
        return
    prev = sc.doc.ModelUnitSystem.ToString()
    if has_user_objects():
        raise RuntimeError("the document is in %s and contains the user's own objects, but this model "
                           "declares units=%r. Changing units would silently rescale the user's work. "
                           "Ask the user: either write the model in %s (units=%r) or use a fresh document."
                           % (prev, units, prev, prev))
    sc.doc.AdjustModelUnitSystem(target, False)
    ctx.warn("document units changed %s -> %s (document had no user objects)" % (prev, units))


def model(params, build, validate=None, name=None, units=None, views=None, clear=True, classes=None):
    """Run a parametric model: merge param overrides, build, validate, measure, capture.

    params   dict of defaults (overrides come from `rh.py run --set k=v` / --params)
    build    build(p, m) -> adds geometry via m.add(part, geometry, ...)
    validate validate(p, m, v) -> records checks on the Validator v
    units    units the params are written in, e.g. "Millimeters" (None = keep the document's)
    views    default capture views for this model (CLI --views overrides)
    clear    delete objects from previous runs of this script first (idempotent re-runs)
    classes  class specification (see load_classes): every component must then carry a
             semantic= class from it (automatic check)
    """
    from . import checks as _checks
    from . import metrics as _metrics
    from . import views as _capture

    ctx = current()
    name = name or _script_name(ctx)
    t0 = time.time()
    p = merge_params(params or {}, ctx.params_override, ctx.params_raw)
    ctx.report["model"] = name
    ctx.report["params"] = _jsonable(p)
    _set_units(units, ctx)
    ctx.report["units"] = sc.doc.ModelUnitSystem.ToString()
    if not units:
        ctx.warn("model() has no units= -- PARAMS are taken as document units (%s). Declare UNITS in the "
                 "script (see the template)." % ctx.report["units"])
    m = Model(ctx, name, p)
    ctx.models.append(m)
    if classes is not None:
        m.classes = load_classes(classes, ctx)
        ctx.report["classes"] = list(m.classes)

    err = None
    rec = sc.doc.BeginUndoRecord("rhx " + name)
    try:
        if clear:
            n, kept = delete_tagged(name)
            ctx.report["cleared_previous"] = n
            if kept:
                ctx.note("kept %d user copies of earlier %s objects (not owned by this run)" % (kept, name))
        ret = build(p, m)
        if isinstance(ret, dict):
            for k, g in ret.items():
                if k not in m.parts:
                    m.add(k, g)
    except Exception:
        err = sys.exc_info()
        ctx.report["pending_error"] = "build() raised %s: %s" % (err[0].__name__, err[1])
    finally:
        if rec:
            sc.doc.EndUndoRecord(rec)
    ctx.report["timing"]["build_s"] = round(time.time() - t0, 3)

    t1 = time.time()
    v = _checks.Validator(m)
    if err is None:
        try:
            _checks.auto_checks(v, m)
            if validate is not None:
                validate(p, m, v)
        except Exception:
            err = sys.exc_info()
            ctx.report["pending_error"] = "validate() raised %s: %s" % (err[0].__name__, err[1])
            v._rec("validate() completed", False, "raised %s: %s -- later checks never ran"
                   % (err[0].__name__, err[1]), kind="auto")
    ctx.report["timing"]["validate_s"] = round(time.time() - t1, 3)

    try:
        ctx.report["metrics"] = _metrics.model_metrics(m)
    except Exception as e:
        ctx.warn("metrics failed: %r" % e)
    ctx.report["components"] = [OrderedDict([("name", n), ("part", pt), ("index", i), ("id", str(g)),
                                             ("semantic", s)]) for n, pt, i, g, s in m.components()]

    # Capture even after an error: partial geometry is the most useful debugging evidence.
    t2 = time.time()
    copts = dict(ctx.capture_opts)
    if copts.get("enabled", True):
        if not copts.get("views"):
            copts["views"] = views or _capture.DEFAULT_VIEWS
        if not copts.get("focus"):
            copts["focus"] = "script:%s" % name
        copts.setdefault("isolate", True)   # show the model alone; `rh.py run --context` keeps the rest visible
        copts.pop("enabled", None)
        try:
            _capture.capture(**copts)
        except Exception as e:
            ctx.warn("capture failed: %s: %s" % (type(e).__name__, e))
    ctx.report["timing"]["capture_s"] = round(time.time() - t2, 3)
    sc.doc.Views.Redraw()

    if ctx.manual:
        _finalize_manual(ctx, err)
    if err is not None:
        raise err[1].with_traceback(err[2])
    return m


def _finalize_manual(ctx, err):
    import traceback
    failed = [c for c in ctx.report["checks"] if not c["ok"]]
    ctx.report["status"] = "error" if err else ("failed" if failed else "ok")
    if err:
        ctx.report["error"] = {"type": err[0].__name__, "message": str(err[1]),
                               "traceback": "".join(traceback.format_exception(*err))}
    with open(os.path.join(ctx.out_dir, "result.json"), "w", encoding="utf-8") as f:
        json.dump(ctx.report, f, indent=1, ensure_ascii=False, default=str)
    print("[rhx] %s: %s, %d/%d checks passed, sheet: %s" % (
        ctx.report.get("model"), ctx.report["status"], len(ctx.report["checks"]) - len(failed),
        len(ctx.report["checks"]), ctx.report.get("sheet")))
    _set_current(None)


# --------------------------------------------------------------------------- json

def _jsonable(x):
    if x is None or isinstance(x, (bool, int, str)):
        return x
    if isinstance(x, float):
        return round(x, 6)
    if isinstance(x, dict):
        return OrderedDict((str(k), _jsonable(v)) for k, v in x.items())
    if isinstance(x, (list, tuple, set)):
        return [_jsonable(v) for v in x]
    if isinstance(x, (rg.Point3d, rg.Vector3d)):
        return [round(x.X, 6), round(x.Y, 6), round(x.Z, 6)]
    if isinstance(x, rg.BoundingBox):
        return {"min": _jsonable(x.Min), "max": _jsonable(x.Max)}
    if isinstance(x, System.Guid):
        return str(x)
    try:
        return float(x)
    except Exception:
        return str(x)
