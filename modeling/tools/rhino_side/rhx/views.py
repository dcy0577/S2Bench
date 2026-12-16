# -*- coding: utf-8 -*-
"""Multi-view screenshots of the live Rhino document + an annotated contact sheet.

All captures go through a temporary *floating* view parked off-screen, so the user's
viewports, cameras and display modes are never touched, and zoom-to-fit is exact for the
capture aspect ratio. Sections use clipping planes bound to that temporary viewport only;
cut faces are filled (darkened layer colour, black outline) via temporary layer section
styles that are restored afterwards.

View spec tokens (strings) -- also accepted as dicts with the same keys:
    iso_sw | iso_se | iso_ne | iso_nw | low_sw | low_ne | under   perspective presets
    axo_sw | axo_ne                                             parallel axonometric presets
    top | bottom | front | back | left | right                  orthographic presets (+ scale bar)
    <preset>:<mode>        e.g. iso_sw:ghosted, front:xray, top:wire, iso_ne:arctic
    sec:z=1500             plan section: keep z<1500, look down        (+ :mode, @preset)
    sec:x=300 / sec:-x=300 keep x>300 (look +X) / keep x<300 (look -X)
    sec:y=200 / sec:-y=200 keep y>200 (look +Y) / keep y<200 (look -Y)
    sec:-z=900             keep z>900, look up
    sec:x=300@iso_sw       same cut, viewed from a 3D preset (camera auto-moved to the cut side)
    dir:1,2,-1[:mode]      custom view direction (camera looks along this vector)
"""
import math
import os
import time

import System
import System.Drawing as SD
import System.Drawing.Drawing2D as SD2
import System.Drawing.Imaging as SDI
import Rhino
import Rhino.Geometry as rg
import scriptcontext as sc

from . import core
from .metrics import unit_abbr, union_bbox

DEFAULT_VIEWS = ["iso_sw", "iso_ne", "top", "front", "right", "iso_sw:ghosted"]

PRESETS = {
    "iso_sw": dict(dir=(1, 1, -0.8)),
    "iso_se": dict(dir=(-1, 1, -0.8)),
    "iso_ne": dict(dir=(-1, -1, -0.8)),
    "iso_nw": dict(dir=(1, -1, -0.8)),
    "low_sw": dict(dir=(1, 0.8, -0.22)),
    "low_ne": dict(dir=(-1, -0.8, -0.22)),
    "under": dict(dir=(1, 1, 0.8)),
    "axo_sw": dict(dir=(1, 1, -0.8), parallel=True),
    "axo_ne": dict(dir=(-1, -1, -0.8), parallel=True),
    "top": dict(dir=(0, 0, -1), up=(0, 1, 0), parallel=True),
    "bottom": dict(dir=(0, 0, 1), up=(0, 1, 0), parallel=True),
    "front": dict(dir=(0, 1, 0), parallel=True),
    "back": dict(dir=(0, -1, 0), parallel=True),
    "left": dict(dir=(1, 0, 0), parallel=True),
    "right": dict(dir=(-1, 0, 0), parallel=True),
}
PRESETS["persp"] = PRESETS["iso_sw"]
PRESETS["iso"] = PRESETS["iso_sw"]

MODE_ALIASES = {
    "shaded": "Shaded", "ghosted": "Ghosted", "ghost": "Ghosted", "xray": "X-Ray", "x-ray": "X-Ray",
    "wire": "Wireframe", "wireframe": "Wireframe", "rendered": "Rendered", "render": "Rendered",
    "arctic": "Arctic", "technical": "Technical", "tech": "Technical", "pen": "Pen",
    "monochrome": "Monochrome", "artistic": "Artistic",
}

SECTION_AXES = {   # token -> (axis index, keep-side normal == default view dir)
    "x": (0, (1, 0, 0)), "-x": (0, (-1, 0, 0)),
    "y": (1, (0, 1, 0)), "-y": (1, (0, -1, 0)),
    "z": (2, (0, 0, -1)), "-z": (2, (0, 0, 1)),
}

TEMP_TAG = "rhx.temp"
BG = SD.Color.FromArgb(255, 255, 255)
INK = SD.Color.FromArgb(30, 30, 30)
LEGEND_LIMIT = 40


# --------------------------------------------------------------------------- spec parsing

def parse_view(tok, default_mode="Shaded"):
    if isinstance(tok, dict):
        d = dict(tok)
        d.setdefault("name", "custom")
        d.setdefault("mode", default_mode)
        d["mode"] = _mode_name(d["mode"])
        d.setdefault("parallel", False)
        return d
    tok = str(tok).strip()
    if tok.startswith("sec:"):
        body = tok[4:]
        mode = default_mode
        if ":" in body:
            body, mode = body.rsplit(":", 1)
        at = None
        if "@" in body:
            body, at = body.split("@", 1)
        if "=" not in body:
            raise ValueError("section spec needs <axis>=<value>, e.g. sec:z=1500 (got %r)" % tok)
        axis, val = body.split("=", 1)
        axis = axis.strip().lower()
        if axis not in SECTION_AXES:
            raise ValueError("section axis must be x,-x,y,-y,z,-z (got %r)" % axis)
        ai, normal = SECTION_AXES[axis]
        value = float(val)
        flipped = False
        if at:
            base = dict(PRESETS[_preset_key(at)])
            d = list(base["dir"])
            # camera must sit on the removed side to see the cut face: dir . normal > 0
            if sum(a * b for a, b in zip(d, normal)) < 0 and d[ai] != 0:
                d[ai] = -d[ai]
                base["dir"] = tuple(d)
                flipped = True
        else:
            base = dict(dir=normal, parallel=True)
            if ai == 2:
                base["up"] = (0, 1, 0)
        base.update(name="sec_%s%s" % (axis.replace("-", "neg"), _num(value)) + ("@" + at if at else "")
                    + ("(cam flipped)" if flipped else ""),
                    mode=_mode_name(mode), section=dict(axis=ai, value=value, normal=normal))
        return base
    if tok.startswith("dir:"):
        body = tok[4:]
        mode = default_mode
        parts = body.split(":")
        if len(parts) > 1:
            body, mode = parts[0], parts[1]
        xyz = [float(c) for c in body.split(",")]
        if len(xyz) != 3 or not any(xyz):
            raise ValueError("dir: needs 3 non-zero components, e.g. dir:1,-2,-0.5 (got %r)" % tok)
        return dict(name="dir_" + "_".join(_num(c) for c in xyz), dir=tuple(xyz), mode=_mode_name(mode),
                    parallel=False)
    mode = default_mode
    if ":" in tok:
        tok, mode = tok.split(":", 1)
    d = dict(PRESETS[_preset_key(tok)])
    d.update(name=tok, mode=_mode_name(mode))
    return d


def _preset_key(k):
    k = k.strip().lower()
    if k not in PRESETS:
        raise ValueError("unknown view preset %r; presets: %s" % (k, ", ".join(sorted(PRESETS))))
    return k


def _num(v):
    return ("%g" % v).replace("-", "m").replace(".", "p")


def _mode_name(m):
    if m is None:
        return "Shaded"
    return MODE_ALIASES.get(str(m).strip().lower(), str(m).strip())


def _find_mode(name):
    want = name.lower()
    for d in Rhino.Display.DisplayModeDescription.GetDisplayModes():
        if d.EnglishName.lower() == want or d.LocalName.lower() == want:
            return d
    names = [d.EnglishName for d in Rhino.Display.DisplayModeDescription.GetDisplayModes()]
    raise ValueError("display mode %r not found; available: %s" % (name, ", ".join(names)))


def _is_textdot(o):
    return isinstance(o.Geometry, rg.TextDot)


# --------------------------------------------------------------------------- capture

def capture(views=None, focus=None, isolate=False, size=None, mode=None, sheet=True, grid=False,
            prefix=None, title=None, pad=0.04, lens=50.0, labels=True, zoom=None, section_fill=True):
    """Capture views of the current document into <job out_dir>/shots and build sheet.png.

    focus        object spec(s) to frame (see rhx.find); default: everything visible
    isolate      hide all other objects while capturing (restored afterwards)
    size         capture width in px (height follows the capture-view aspect), default 1000
    mode         default display mode for tokens without ':mode'
    labels       False hides TextDot labels during the capture
    zoom         (x, y, z, r) or "x,y,z,r": frame a cube of half-size r around a point (close-up)
    section_fill fill cut faces in sec: views (darkened layer colour + outline)
    prefix       filename prefix, lets several captures in one job coexist
    Returns dict(shots=[paths], sheet=path).
    """
    ctx = core.current()
    t0 = time.time()
    _sweep_temp()
    default_mode = _mode_name(mode or "Shaded")
    specs = []
    for v in (views or DEFAULT_VIEWS):
        try:
            spec = parse_view(v, default_mode)
            _find_mode(spec["mode"])          # unknown display mode: skip just this view
            specs.append(spec)
        except (ValueError, KeyError) as e:
            ctx.warn("capture: skipped view %r: %s" % (v, e))
    if not specs:
        raise ValueError("no valid view specs in %r" % (views,))
    width = int(size[0] if isinstance(size, (list, tuple)) else (size or 1000))

    visible = [o for o in core.find("all") if o.Visible]
    focus_objs = [o for o in core.find(focus or "all") if o.Visible]
    if not focus_objs and focus:
        ctx.warn("capture: focus %r matched no visible objects; framing everything" % (focus,))
        focus_objs = visible
        isolate = False
    if not focus_objs:
        ctx.warn("capture: document has no visible objects -- nothing to frame")
    solid_objs = [o for o in focus_objs if not _is_textdot(o)] or focus_objs
    bbox = union_bbox([o.Geometry for o in focus_objs]) if focus_objs else rg.BoundingBox(
        rg.Point3d(-500, -500, 0), rg.Point3d(500, 500, 500))
    model_bbox = union_bbox([o.Geometry for o in solid_objs]) if solid_objs else bbox
    if zoom is not None:
        z = [float(c) for c in (zoom.split(",") if isinstance(zoom, str) else zoom)]
        if len(z) != 4:
            raise ValueError("zoom needs x,y,z,r (got %r)" % (zoom,))
        c, r = rg.Point3d(z[0], z[1], z[2]), abs(z[3])
        bbox = rg.BoundingBox(c - rg.Vector3d(r, r, r), c + rg.Vector3d(r, r, r))
    if bbox.Diagonal.Length < 1e-9:
        bbox.Inflate(1.0)

    shots_dir = os.path.join(ctx.out_dir, "shots")
    if not os.path.isdir(shots_dir):
        os.makedirs(shots_dir)

    redraw_was = sc.doc.Views.RedrawEnabled
    active = sc.doc.Views.ActiveView
    view = sc.doc.Views.Add("rhx_capture", Rhino.Display.DefinedViewportProjection.Perspective,
                            SD.Rectangle(-4200, 80, 800, 600), True)
    if view is None:
        raise RuntimeError("could not create the floating capture view")
    hidden, styled = [], {}
    paths, panels = [], []
    try:
        sc.doc.Views.RedrawEnabled = True
        if isolate and focus_objs:
            keep = set(str(o.Id) for o in focus_objs)
            for o in visible:
                if str(o.Id) not in keep and sc.doc.Objects.Hide(o, True):
                    hidden.append(o.Id)
        if not labels:
            for o in visible:
                if _is_textdot(o) and o.Visible and sc.doc.Objects.Hide(o, True):
                    hidden.append(o.Id)
        if section_fill and any(s.get("section") for s in specs):
            styled = _apply_section_fill(focus_objs if isolate else visible)
        vp = view.ActiveViewport
        vp.ConstructionGridVisible = bool(grid)
        vp.ConstructionAxesVisible = bool(grid)
        vp.WorldAxesVisible = False
        cw, ch = vp.Size.Width, vp.Size.Height
        height = int(round(width * ch / float(cw)))
        frame_objs = focus_objs if zoom is None else []
        for i, spec in enumerate(specs):
            img_path = os.path.join(shots_dir, "%s%02d_%s.png" % (prefix + "_" if prefix else "", i + 1,
                                                                    _safe(spec["name"] + ("_" + spec["mode"].lower() if spec["mode"] != "Shaded" else ""))))
            info, raw = _capture_one(view, vp, spec, bbox, frame_objs, width, height, img_path, pad, lens, ctx,
                                     zoomed=zoom is not None)
            paths.append(img_path)
            panels.append((raw, info))
    finally:
        try:
            view.Close()
        except Exception:
            pass
        for gid in hidden:
            sc.doc.Objects.Show(gid, True)
        _restore_section_fill(styled)
        if active is not None:
            try:
                sc.doc.Views.ActiveView = active
            except Exception:
                pass
        sc.doc.Views.RedrawEnabled = redraw_was
        sc.doc.Views.Redraw()

    sheet_path = None
    try:
        if sheet and panels:
            sheet_path = os.path.join(ctx.out_dir, "%ssheet.png" % (prefix + "_" if prefix else ""))
            if isolate:
                legend_objs = focus_objs
            elif zoom is not None:   # everything that can appear in the close-up
                legend_objs = [o for o in visible if
                               rg.BoundingBox.Intersection(o.Geometry.GetBoundingBox(True), bbox).IsValid]
            else:
                legend_objs = visible
            _contact_sheet(panels, sheet_path, ctx, model_bbox, solid_objs, legend_objs, focus_objs, title,
                           zoomed=zoom is not None)
    finally:
        for raw, _ in panels:
            raw.Dispose()
    ctx.report["shots"].extend(paths)
    if sheet_path:
        if ctx.report.get("sheet"):
            ctx.report.setdefault("extra_sheets", []).append(sheet_path)
        else:
            ctx.report["sheet"] = sheet_path
    ctx.captured = True
    ctx.report["timing"]["capture_last_s"] = round(time.time() - t0, 3)
    return dict(shots=paths, sheet=sheet_path)


def _kept_bbox(objs, fallback, ai, val, normal):
    """Union of the object bboxes clipped to the kept half-space (tight framing for sections)."""
    bb = rg.BoundingBox.Empty
    for o in objs:
        b = o.Geometry.GetBoundingBox(True)
        mn, mx = [b.Min.X, b.Min.Y, b.Min.Z], [b.Max.X, b.Max.Y, b.Max.Z]
        if normal[ai] > 0:
            mn[ai] = max(mn[ai], val)
        else:
            mx[ai] = min(mx[ai], val)
        if mn[ai] <= mx[ai]:
            bb.Union(rg.BoundingBox(rg.Point3d(*mn), rg.Point3d(*mx)))
    return bb if bb.IsValid else fallback


def _capture_one(view, vp, spec, bbox, frame_objs, width, height, path, pad, lens, ctx, zoomed=False):
    d = rg.Vector3d(*spec["dir"])
    d.Unitize()
    up = rg.Vector3d(*spec.get("up", (0, 0, 1)))
    if abs(rg.Vector3d.Multiply(d, up)) > 0.999:   # up parallel to dir: pick another
        up = rg.Vector3d(0, 1, 0)
    if spec.get("parallel"):
        vp.ChangeToParallelProjection(True)
    else:
        vp.ChangeToPerspectiveProjection(True, lens)
    fit = rg.BoundingBox(bbox.Min, bbox.Max)
    clip_id = None
    sec = spec.get("section")
    info = dict(name=spec["name"], mode=spec["mode"], parallel=bool(spec.get("parallel")))
    if sec:
        ai, val, normal = sec["axis"], sec["value"], sec["normal"]
        lo = [bbox.Min.X, bbox.Min.Y, bbox.Min.Z][ai]
        hi = [bbox.Max.X, bbox.Max.Y, bbox.Max.Z][ai]
        if val <= lo or val >= hi:
            ctx.warn("section %s misses the framed geometry (%s range %s..%s) -- nothing is cut"
                     % (spec["name"], "xyz"[ai], round(lo, 3), round(hi, 3)))
            info["name"] += " NO CUT"
        else:
            fit = _kept_bbox(frame_objs, fit, ai, val, normal) if frame_objs else fit
            if not frame_objs:   # zoom box: just halve it
                mn, mx = [fit.Min.X, fit.Min.Y, fit.Min.Z], [fit.Max.X, fit.Max.Y, fit.Max.Z]
                if normal[ai] > 0:
                    mn[ai] = max(mn[ai], val)
                else:
                    mx[ai] = min(mx[ai], val)
                fit = rg.BoundingBox(rg.Point3d(*mn), rg.Point3d(*mx))
        origin = [bbox.Center.X, bbox.Center.Y, bbox.Center.Z]
        origin[ai] = val
        plane = rg.Plane(rg.Point3d(*origin), rg.Vector3d(*normal))
        span = bbox.Diagonal.Length * 1.5 + 1.0
        attr = Rhino.DocObjects.ObjectAttributes()
        attr.Name = "rhx_temp_clip"
        attr.SetUserString(TEMP_TAG, "1")
        clip_id = sc.doc.Objects.AddClippingPlane(plane, span, span, [vp.Id], attr)
        if clip_id != System.Guid.Empty:
            sc.doc.Objects.Hide(clip_id, True)
    try:
        c = fit.Center
        dist = max(fit.Diagonal.Length, 1.0) * 3.0
        vp.SetCameraLocations(c, c - d * dist)
        vp.CameraUp = up
        z = rg.BoundingBox(fit.Min, fit.Max)
        z.Inflate(max(fit.Diagonal.Length * pad, 1e-6))
        if zoomed and not spec.get("parallel"):
            # close-up in perspective: place the camera so the zoom cube's bounding sphere just fits
            # the narrower field-of-view half-angle (ZoomBoundingBox stays far too loose here)
            try:
                res = Rhino.DocObjects.ViewportInfo(vp).GetCameraAngles()   # (ok, half diag, half vert, half horiz)
                half = min(res[2], res[3]) if res[0] else math.radians(13.5)
            except Exception:
                half = math.radians(13.5)
            r = 0.5 * z.Diagonal.Length
            vp.SetCameraLocations(c, c - d * (r / math.sin(max(half, 0.05))))
            vp.CameraUp = up
        else:
            vp.ZoomBoundingBox(z)
        mode = _find_mode(spec["mode"])
        view.Redraw()
        bmp = view.CaptureToBitmap(SD.Size(width, height), mode)
        if bmp is None:
            raise RuntimeError("CaptureToBitmap returned None for view %s" % spec["name"])
        axis_aligned = abs(d.X) > 0.999 or abs(d.Y) > 0.999 or abs(d.Z) > 0.999
        info["hint"] = _camera_hint(vp, d, bool(spec.get("parallel")))
        if spec.get("parallel") and axis_aligned:   # oblique parallel views foreshorten: no scale bar
            res = vp.GetFrustum()
            l, r = res[1], res[2]
            info["units_per_px"] = (r - l) / float(width)
        raw = bmp.Clone()
        g = SD.Graphics.FromImage(bmp)
        try:
            _draw_overlay(g, 0, 0, bmp.Width, bmp.Height, info, info.get("units_per_px"), big=True)
        finally:
            g.Dispose()
        bmp.Save(path, SDI.ImageFormat.Png)
        bmp.Dispose()
        return info, raw
    finally:
        if clip_id is not None and clip_id != System.Guid.Empty:
            _delete_id(clip_id)


def _apply_section_fill(objs):
    """Temporarily give the layers of objs a solid section fill (darker layer colour, black
    outline). Returns {layer index: previous custom style or None} for _restore_section_fill."""
    saved = {}
    try:
        FR = type(Rhino.DocObjects.SectionStyle().SectionFillRule)
        for li in sorted(set(o.Attributes.LayerIndex for o in objs)):
            lay = sc.doc.Layers[li]
            saved[li] = lay.GetCustomSectionStyle()
            col = lay.Color
            s = Rhino.DocObjects.SectionStyle()
            s.BackgroundFillMode = Rhino.DocObjects.SectionBackgroundFillMode.SolidColor
            s.BackgroundFillColor = SD.Color.FromArgb(int(col.R * 0.5), int(col.G * 0.5), int(col.B * 0.5))
            s.BoundaryVisible = True
            s.BoundaryColor = SD.Color.Black
            s.BoundaryWidthScale = 2.0
            s.SectionFillRule = getattr(FR, "SolidObjects")
            lay.SetCustomSectionStyle(s)
    except Exception:
        pass   # older Rhino without section styles: plain clipping
    return saved


def _restore_section_fill(saved):
    for li, old in saved.items():
        try:
            lay = sc.doc.Layers[li]
            if old is None:
                lay.RemoveCustomSectionStyle()
            else:
                lay.SetCustomSectionStyle(old)
        except Exception:
            pass


def _delete_id(gid):
    o = sc.doc.Objects.FindId(gid)
    if o is not None:
        sc.doc.Objects.Delete(o, True, True)


def _sweep_temp():
    """Remove temporary objects (clipping planes) left behind by an interrupted capture."""
    n = 0
    for o in core.all_objects(include_hidden=True):
        if o.Attributes.GetUserString(TEMP_TAG) == "1":
            if sc.doc.Objects.Delete(o, True, True):
                n += 1
    return n


def _axis_name(v):
    comps = [(abs(v.X), "X", v.X), (abs(v.Y), "Y", v.Y), (abs(v.Z), "Z", v.Z)]
    comps.sort(reverse=True)
    out = ""
    for mag, ax, val in comps:
        if mag > 0.35:
            out += ("+" if val > 0 else "-") + ax
    return out


def _camera_hint(vp, d, parallel):
    """Orthographic: which world axes point right/up on screen. Perspective: where the camera is."""
    if parallel and (abs(d.X) > 0.999 or abs(d.Y) > 0.999 or abs(d.Z) > 0.999):
        return "screen right = %s, up = %s" % (_axis_name(vp.CameraX), _axis_name(vp.CameraY))
    off = -d   # camera offset from target
    ns = "N" if off.Y > 0.2 else ("S" if off.Y < -0.2 else "")
    ew = "E" if off.X > 0.2 else ("W" if off.X < -0.2 else "")
    horiz = math.hypot(off.X, off.Y)
    elev = math.degrees(math.atan2(off.Z, horiz))
    where = (ns + ew) or "overhead"
    return "camera %s, %d deg %s%s" % (where, abs(round(elev)), "above" if elev >= 0 else "below",
                                       " (axonometric, not to scale)" if parallel else "")


def _safe(s):
    return "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in s)


# --------------------------------------------------------------------------- drawing

def _font(size, bold=False):
    style = SD.FontStyle.Bold if bold else SD.FontStyle.Regular
    for fam in ("Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", "Arial"):
        try:
            f = SD.Font(fam, float(size), style, SD.GraphicsUnit.Pixel)
            if f.Name == fam:
                return f
        except Exception:
            continue
    return SD.Font(SD.FontFamily.GenericSansSerif, float(size), style, SD.GraphicsUnit.Pixel)


def _nice(x):
    if x <= 0:
        return 1.0
    e = math.floor(math.log10(x))
    for m in (1, 2, 5, 10):
        if m * 10 ** e >= x * 0.999:
            return m * 10 ** e
    return 10 ** (e + 1)


def _draw_overlay(g, x0, y0, w, h, info, upp, big=True):
    """View label (top-left) and, for axis-aligned orthographic views, a scale bar (bottom-left).
    upp = world units per pixel *of the target area*."""
    g.SmoothingMode = SD2.SmoothingMode.AntiAlias
    g.TextRenderingHint = SD.Text.TextRenderingHint.AntiAlias
    f = _font(20 if big else 14, True)
    fs = _font(15 if big else 11)
    white = SD.SolidBrush(SD.Color.FromArgb(215, 255, 255, 255))
    label = "%s  [%s]" % (info["name"], info["mode"])
    sz = g.MeasureString(label, f)
    sz2 = g.MeasureString(info["hint"], fs)
    g.FillRectangle(white, x0, y0, int(max(sz.Width, sz2.Width)) + 12, int(sz.Height + sz2.Height) + 6)
    ink = SD.Color.FromArgb(200, 30, 30) if "NO CUT" in info["name"] else INK
    g.DrawString(label, f, SD.SolidBrush(ink), float(x0 + 5), float(y0 + 2))
    g.DrawString(info["hint"], fs, SD.SolidBrush(SD.Color.FromArgb(70, 70, 70)), float(x0 + 5), float(y0 + 2 + sz.Height))
    if upp:
        length = _nice(w * 0.2 * upp)
        px = length / upp
        bx, by = x0 + 14, y0 + h - (18 if big else 12)
        text = "%s %s" % ("%g" % length, unit_abbr())
        tsz = g.MeasureString(text, fs)
        g.FillRectangle(white, bx - 8, by - int(tsz.Height) - 2, int(px + tsz.Width) + 26, int(tsz.Height) + 14)
        pen = SD.Pen(INK, 3.0 if big else 2.0)
        tick = 7 if big else 5
        g.DrawLine(pen, float(bx), float(by), float(bx + px), float(by))
        g.DrawLine(pen, float(bx), float(by - tick), float(bx), float(by + tick))
        g.DrawLine(pen, float(bx + px), float(by - tick), float(bx + px), float(by + tick))
        g.DrawString(text, fs, SD.SolidBrush(INK), float(bx + px + 8), float(by - tsz.Height / 2.0))


def _contact_sheet(panels, path, ctx, bbox, solid_objs, legend_objs, focus_objs, title, zoomed=False):
    n = len(panels)
    cols = 3 if n >= 5 or n == 3 else (2 if n >= 2 else 1)
    rows = int(math.ceil(n / float(cols)))
    pw = 520 if cols == 3 else (700 if cols == 2 else 1000)
    first = panels[0][0]
    ph = int(round(pw * first.Height / float(first.Width)))
    header_h = 64
    legend = _legend_items(legend_objs, focus_objs)
    leg_rows = int(math.ceil(len(legend) / 4.0)) if legend else 0
    legend_h = 10 + 24 * leg_rows if leg_rows else 0
    gap = 6
    W = cols * pw + (cols + 1) * gap
    H = header_h + rows * ph + (rows + 1) * gap + legend_h
    sheet = SD.Bitmap(W, H)
    g = SD.Graphics.FromImage(sheet)
    try:
        g.Clear(BG)
        g.InterpolationMode = SD2.InterpolationMode.HighQualityBicubic
        g.SmoothingMode = SD2.SmoothingMode.AntiAlias
        g.TextRenderingHint = SD.Text.TextRenderingHint.AntiAlias
        rep = ctx.report
        u = unit_abbr()
        sx, sy, sz = bbox.Max.X - bbox.Min.X, bbox.Max.Y - bbox.Min.Y, bbox.Max.Z - bbox.Min.Z
        checks = rep.get("checks") or []
        failed = [c for c in checks if not c["ok"]]
        t = title or rep.get("model") or {"shot": "scene", "exec": "cell", "cmd": "command"}.get(ctx.kind, ctx.kind)
        g.DrawString(u"%s   ·   %s" % (t, ctx.id), _font(20, True), SD.SolidBrush(INK), 10.0, 6.0)
        line2 = "bbox %s x %s x %s %s   |   %d objects%s" % (_n(sx), _n(sy), _n(sz), u, len(solid_objs),
                                                           " (labels excluded)" if len(solid_objs) != len(focus_objs) else "")
        if zoomed:
            line2 += "   |   ZOOMED close-up"
        if checks:
            line2 += "   |   checks %d/%d passed" % (len(checks) - len(failed), len(checks))
        g.DrawString(line2, _font(15), SD.SolidBrush(SD.Color.FromArgb(70, 70, 70)), 10.0, 36.0)
        badge, col = None, None
        if rep.get("pending_error"):
            badge, col = "ERROR: " + rep["pending_error"][:70], SD.Color.FromArgb(160, 0, 0)
        elif checks:
            badge = "FAILED: " + ", ".join(c["name"] for c in failed[:3]) if failed else "ALL CHECKS PASS"
            col = SD.Color.FromArgb(200, 40, 40) if failed else SD.Color.FromArgb(30, 140, 60)
        if badge:
            bf = _font(14, True)
            bsz = g.MeasureString(badge, bf)
            bx = max(W - int(bsz.Width) - 18, 10)
            g.FillRectangle(SD.SolidBrush(col), bx - 6, 8, int(bsz.Width) + 12, int(bsz.Height) + 6)
            g.DrawString(badge, bf, SD.SolidBrush(SD.Color.White), float(bx), 11.0)
        for i, (img, info) in enumerate(panels):
            r, c = divmod(i, cols)
            x = gap + c * (pw + gap)
            y = header_h + gap + r * (ph + gap)
            s = min(pw / float(img.Width), ph / float(img.Height))
            w2, h2 = int(img.Width * s), int(img.Height * s)
            px, py = x + (pw - w2) // 2, y + (ph - h2) // 2
            g.DrawImage(img, SD.Rectangle(px, py, w2, h2))
            upp = info.get("units_per_px")
            _draw_overlay(g, px, py, w2, h2, info, (upp / s) if upp else None, big=False)
            g.DrawRectangle(SD.Pen(SD.Color.FromArgb(180, 180, 180), 1.0), x, y, pw, ph)
            g.DrawString(str(i + 1), _font(14, True), SD.SolidBrush(SD.Color.FromArgb(150, 150, 150)),
                         float(x + pw - 22), float(y + 4))
        if legend:
            y0 = header_h + rows * ph + (rows + 1) * gap + 4
            colw = (W - 20) // 4
            lf, lfb = _font(14), _font(14, True)
            for i, (name, color, cnt, is_focus) in enumerate(legend):
                r, c = divmod(i, 4)
                x = 10 + c * colw
                y = y0 + r * 24
                if color is not None:
                    g.FillRectangle(SD.SolidBrush(color), x, y + 3, 16, 16)
                    g.DrawRectangle(SD.Pen(SD.Color.FromArgb(90, 90, 90), 1.0), x, y + 3, 16, 16)
                text = "%s (%d)" % (name, cnt) if cnt is not None else name
                g.DrawString(text, lfb if is_focus else lf, SD.SolidBrush(INK), float(x + 22), float(y + 1))
        sheet.Save(path, SDI.ImageFormat.Png)
    finally:
        g.Dispose()
        sheet.Dispose()


def _legend_items(objs, focus_objs):
    """(name, colour, count, is_focus) per layer (or per object colour). Focus layers in bold."""
    focus_layers = set(o.Attributes.LayerIndex for o in focus_objs)
    counts, order = {}, []
    for o in objs:
        lay = sc.doc.Layers[o.Attributes.LayerIndex]
        if o.Attributes.ColorSource == Rhino.DocObjects.ObjectColorSource.ColorFromObject:
            key = ("obj", o.Attributes.ObjectColor.ToArgb(), lay.FullPath)
            color = o.Attributes.ObjectColor
        else:
            key = ("lay", lay.Color.ToArgb(), lay.FullPath)
            color = lay.Color
        if key not in counts:
            counts[key] = [color, 0, o.Attributes.LayerIndex in focus_layers]
            order.append(key)
        counts[key][1] += 1
    out = []
    for key in order[:LEGEND_LIMIT]:
        path = key[2]
        name = path.split("::")[-1] if "::" in path else path
        if key[0] == "obj":
            name += "*"
        out.append((name, counts[key][0], counts[key][1], counts[key][2] and len(focus_layers) < len(set(
            o.Attributes.LayerIndex for o in objs))))
    if len(order) > LEGEND_LIMIT:
        out.append(("+%d more layers (see report)" % (len(order) - LEGEND_LIMIT), None, None, False))
    return out


def _n(x):
    if abs(x) >= 100:
        return "%d" % round(x)
    return ("%.2f" % x).rstrip("0").rstrip(".")
