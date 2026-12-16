#! python3
"""
MODEL       example_spiral_stair                      (file: models/example_spiral_stair.py)
INTENT      Spiral staircase around a central column. 17 wedge treads (annular sectors
            r 100..1000, 22.5 deg each, 40 thick), each rotated 22.5 deg from the previous one,
            rising 175 per tread (top of tread i at 175*(i+1)). A helical handrail (pipe r=25)
            runs over the outer edge 900 above every tread nose, carried by one baluster (r=12)
            per tread, standing on the tread and trimmed to the underside of the handrail.
            Ascent is counter-clockwise (seen from above). The NOSE of tread i is its leading
            radial edge at angle i*22.5 deg (the edge you step onto from tread i-1).
            Handrail centreline radius = 950 (50 in from the tread edge, so the balusters stand
            fully on the treads); balusters sit at mid-tread angle (i+0.5)*22.5 deg.
FRAME       units mm | origin = column axis at floor | +Z up | +X = nose of the first tread
            (angle 0) | angles counter-clockwise from +X
ACCEPTANCE
  - column d=200, h=3150, standing on z=0; all parts closed solids
  - 17 treads; tread i top at 175*(i+1), 40 thick, spans [i*22.5, (i+1)*22.5] deg, r 100..1000
  - every tread touches the column, no tread clashes with the column or another tread
  - handrail centreline is exactly 900 above every tread nose (measured on the brep)
  - 17 balusters; each touches its tread and the handrail, no interpenetration
  - everything is one connected assembly, lowest point on z=0
  - walking line (centre of clear width column..handrail) is sensible: rise 150..220,
    centre going >= 190, 2R+G in 480..800 (BS 5395-2 style limits, private spiral stair),
    headroom tread -> tread one turn above >= 2000
RUN         python tools/rh.py run models/example_spiral_stair.py [--set n_treads=17 ...]
"""
import math

import Rhino.Geometry as rg

try:
    import rhx
except ImportError:  # opened in Rhino's own script editor instead of via tools/rh.py
    import os
    import sys
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools", "rhino_side"))
    import rhx

# ---------------------------------------------------------------- parameters
UNITS = "Millimeters"

PARAMS = dict(
    col_d=200.0,         # mm, central column diameter
    col_h=3150.0,        # mm, central column height
    n_treads=17,         # number of treads
    rise=175.0,          # mm, rise per tread (top of tread i at rise*(i+1))
    step_deg=22.5,       # deg, angular width of a tread = rotation between consecutive treads
    tread_r0=100.0,      # mm, tread inner radius (= column radius -> touches the column)
    tread_r1=1000.0,     # mm, tread outer radius
    tread_t=40.0,        # mm, tread thickness
    rail_h=900.0,        # mm, handrail centreline height above each tread nose
    rail_inset=50.0,     # mm, handrail centreline inset from the tread outer edge
    rail_r=25.0,         # mm, handrail pipe radius
    bal_r=12.0,          # mm, baluster radius
    bal_overshoot=10.0,  # mm, raw baluster runs this far past the rail centreline before trimming
    headroom_min=2000.0, # mm, required clear headroom tread -> tread above
)

VIEWS = ["low_sw", "iso_ne", "top", "front", "sec:y=0", "sec:z=1100@iso_sw"]


# ---------------------------------------------------------------- helpers
def rail_radius(p):
    return p["tread_r1"] - p["rail_inset"]


def nose_angle(p, i):
    return math.radians(p["step_deg"] * i)


def tread_top(p, i):
    return p["rise"] * (i + 1)


def place(geo, p, i):
    """Rotate a copy of base geometry by i steps about Z and lift it to tread i's top."""
    g = geo.Duplicate()
    g.Transform(rg.Transform.Rotation(nose_angle(p, i), rg.Vector3d.ZAxis, rg.Point3d.Origin))
    g.Transform(rg.Transform.Translation(0, 0, tread_top(p, i)))
    return g


def base_tread(p):
    """Tread 0 shape between angles 0..step, top at z=0, bottom at -tread_t."""
    a = math.radians(p["step_deg"])
    pl = rg.Plane(rg.Point3d(0, 0, -p["tread_t"]), rg.Vector3d.ZAxis)
    outer = rg.Arc(rg.Circle(pl, p["tread_r1"]), rg.Interval(0, a)).ToNurbsCurve()
    inner = rg.Arc(rg.Circle(pl, p["tread_r0"]), rg.Interval(0, a)).ToNurbsCurve()
    inner.Reverse()
    loop = rg.Curve.JoinCurves([outer, rg.LineCurve(outer.PointAtEnd, inner.PointAtStart), inner,
                                rg.LineCurve(inner.PointAtEnd, outer.PointAtStart)])
    if not loop or len(loop) != 1 or not loop[0].IsClosed:
        raise RuntimeError("tread outline did not close")
    ext = rg.Extrusion.Create(loop[0], p["tread_t"], True)
    if ext is None:
        raise RuntimeError("tread extrusion failed")
    b = ext.ToBrep()
    bb = b.GetBoundingBox(True)
    if bb.Min.Z < -p["tread_t"] - 1e-6:   # Extrusion.Create may extrude along -Z
        b.Translate(rg.Vector3d(0, 0, p["tread_t"]))
    if b.SolidOrientation == rg.BrepSolidOrientation.Inward:
        b.Flip()
    return b


def rail_curve(p):
    """Helix through the points rail_h above each nose: z = rise + rail_h at angle 0,
    climbing `rise` per `step_deg`, over the full run of all treads."""
    R = rail_radius(p)
    z0 = tread_top(p, 0) + p["rail_h"]
    pitch = p["rise"] * 360.0 / p["step_deg"]
    turns = p["n_treads"] * p["step_deg"] / 360.0
    crv = rg.NurbsCurve.CreateSpiral(rg.Point3d(0, 0, z0), rg.Vector3d.ZAxis, rg.Point3d(R, 0, z0),
                                     pitch, turns, R, R)
    if crv is None or not crv.IsValid:
        raise RuntimeError("handrail helix failed")
    return crv


# ---------------------------------------------------------------- geometry
def build(p, m):
    n = int(p["n_treads"])
    col_r = p["col_d"] / 2.0

    col = rg.Cylinder(rg.Circle(rg.Plane.WorldXY, col_r), p["col_h"]).ToBrep(True, True)
    m.add("column", col, color=(120, 120, 120))

    tread0 = base_tread(p)
    for i in range(n):
        m.add("treads", place(tread0, p, i), color=(196, 140, 80))

    rail_crv = rail_curve(p)
    pipes = rg.Brep.CreatePipe(rail_crv, p["rail_r"], False, rg.PipeCapMode.Flat, True, m.tol, m.angle_tol)
    if not pipes or len(pipes) != 1:
        raise RuntimeError("handrail pipe failed: %r" % (pipes,))
    rail = pipes[0]
    if rail.SolidOrientation == rg.BrepSolidOrientation.Inward:
        rail.Flip()
    m.add("handrail", rail, color=(31, 119, 180))

    # Baluster: from tread top up past the rail centreline, then trimmed by the rail pipe so its top
    # is exactly the pipe's underside (touching, not interpenetrating).
    R = rail_radius(p)
    a_mid = math.radians(p["step_deg"] / 2.0)
    rail_dz_mid = p["rail_h"] + p["rise"] * 0.5     # rail centreline above tread top at mid-tread angle
    base = rg.Point3d(R * math.cos(a_mid), R * math.sin(a_mid), 0.0)
    raw = rg.Cylinder(rg.Circle(rg.Plane(base, rg.Vector3d.ZAxis), p["bal_r"]),
                      rail_dz_mid + p["bal_overshoot"]).ToBrep(True, True)
    for i in range(n):
        b = place(raw, p, i)
        cut = rg.Brep.CreateBooleanDifference(b, rail, m.tol)
        if not cut:
            raise RuntimeError("baluster %d: boolean difference with handrail failed" % i)
        if len(cut) != 1:
            raise RuntimeError("baluster %d: difference gave %d pieces" % (i, len(cut)))
        m.add("balusters", cut[0], color=(214, 39, 40))

    # walking line (centre of the clear width between column surface and handrail inner face)
    r_in, r_out = col_r, R - p["rail_r"]
    r_w = 0.5 * (r_in + r_out)
    a_wl = nose_angle(p, 4.5)
    m.label("walking line r=%.0f" % r_w, (r_w * math.cos(a_wl), r_w * math.sin(a_wl), tread_top(p, 4) + 60))
    m.label("tread 0", (p["tread_r1"] * 0.45, 90, tread_top(p, 0) + 60))
    m.label("tread %d" % (n - 1), (p["tread_r1"] * 0.8 * math.cos(nose_angle(p, n - 0.5)),
                                   p["tread_r1"] * 0.8 * math.sin(nose_angle(p, n - 0.5)), tread_top(p, n - 1) + 60))


# ---------------------------------------------------------------- acceptance
def validate(p, m, v):
    n = int(p["n_treads"])
    col_r = p["col_d"] / 2.0
    R = rail_radius(p)

    v.solid(["column", "treads", "handrail", "balusters"])
    v.count("column", n=1)
    v.count("treads", n=n)
    v.count("handrail", n=1)
    v.count("balusters", n=n)
    v.bbox("column", size=[p["col_d"], p["col_d"], p["col_h"]], min=[None, None, 0], tol=0.5)
    v.on_ground()

    # each tread: height, thickness, angular span, radii
    treads = m.get("treads")
    bad = []
    for i, t in enumerate(treads):
        bb = t.GetBoundingBox(True)
        vmp = rg.VolumeMassProperties.Compute(t)
        c = vmp.Centroid
        ang = math.degrees(math.atan2(c.Y, c.X)) % 360.0
        exp_ang = (p["step_deg"] * (i + 0.5)) % 360.0
        d_ang = (ang - exp_ang + 180.0) % 360.0 - 180.0
        exp_vol = math.radians(p["step_deg"]) / 2.0 * (p["tread_r1"] ** 2 - p["tread_r0"] ** 2) * p["tread_t"]
        errs = []
        if abs(bb.Max.Z - tread_top(p, i)) > 0.01:
            errs.append("top %.2f" % bb.Max.Z)
        if abs(bb.Max.Z - bb.Min.Z - p["tread_t"]) > 0.01:
            errs.append("thick %.2f" % (bb.Max.Z - bb.Min.Z))
        if abs(d_ang) > 0.01:
            errs.append("centroid angle %.3f vs %.3f" % (ang, exp_ang))
        if abs(vmp.Volume / exp_vol - 1.0) > 1e-3:
            errs.append("volume %.0f vs %.0f" % (vmp.Volume, exp_vol))
        if errs:
            bad.append("tread %d: %s" % (i, ", ".join(errs)))
    v.check("tread i: top=rise*(i+1), t=40, centred at (i+0.5)*22.5 deg, sector volume",
            not bad and len(treads) == n, "; ".join(bad) or "all %d ok" % len(treads))

    v.touching("treads", "column", name="every tread touches the column")
    v.no_clash("treads", "column", name="treads don't interpenetrate the column")
    v.no_clash("treads", name="treads don't clash with each other")

    # handrail centreline 900 above each nose, measured on the rail BREP: a vertical line at the
    # nose (radius R) hits the pipe's top surface at z_c + r/cos(alpha) (alpha = helix slope).
    # Only the UPPER hit is used: at the first nose the rail starts with a flat cap through the
    # centreline, so the lower hit lands on the cap face (run 2 measured 913.8 there -- a wrong
    # measurement, not wrong geometry). The upper hit lies on the lateral surface at every nose.
    rail = m.get("handrail")[0]
    slope = p["rise"] / (R * math.radians(p["step_deg"]))
    off = p["rail_r"] * math.sqrt(1.0 + slope * slope)    # r / cos(alpha)
    devs = []
    for i in range(n):
        a = nose_angle(p, i)
        x, y = R * math.cos(a), R * math.sin(a)
        ln = rg.LineCurve(rg.Point3d(x, y, -100), rg.Point3d(x, y, 10000))
        ok, ov, hits = rg.Intersect.Intersection.CurveBrep(ln, rail, m.tol)
        zs = sorted(h.Z for h in hits) if ok else []
        # the rail passes the same plan point again one turn later -> only hits near the expected top
        exp = tread_top(p, i) + p["rail_h"]
        ups = [z for z in zs if exp < z < exp + 2 * off]
        if not ups:
            devs.append((i, None))
            continue
        z_up = min(ups, key=lambda z: abs(z - (exp + off)))
        devs.append((i, z_up - off - tread_top(p, i)))
    worst = max((abs(d - p["rail_h"]) if d is not None else 1e9) for _, d in devs)
    v.check("handrail centreline 900 above every tread nose", worst < 0.5,
            "worst deviation %.3f mm; heights %s" % (worst, [round(d, 2) if d is not None else None for _, d in devs]))

    v.touching("balusters", "treads", name="every baluster stands on a tread")
    v.touching("balusters", "handrail", name="every baluster reaches the handrail")
    v.no_clash("balusters", ["treads", "handrail"], name="balusters don't interpenetrate treads/handrail")
    v.no_clash("handrail", ["treads", "column"], name="handrail clear of treads and column")
    v.connected()

    # walking line
    r_w = 0.5 * (col_r + (R - p["rail_r"]))
    going = r_w * math.radians(p["step_deg"])
    rise = p["rise"]
    v.between("rise", rise, 150.0, 220.0)
    v.between("centre going on walking line r=%.1f" % r_w, going, 190.0, 400.0)
    v.between("step formula 2R+G", 2 * rise + going, 480.0, 800.0)
    # headroom: tread top -> underside of the tread one full turn above
    per_turn = int(round(360.0 / p["step_deg"]))
    heads = []
    for i in range(n - per_turn):
        heads.append(v.bbox_of(treads[i + per_turn]).Min.Z - v.bbox_of(treads[i]).Max.Z)
    if heads:
        v.between("headroom tread -> tread above", min(heads), p["headroom_min"], 1e9)

    m.metric("walking_line_r_mm", r_w)
    m.metric("going_walking_line_mm", going)
    m.metric("going_inner_at_column_mm", col_r * math.radians(p["step_deg"]))
    m.metric("going_outer_mm", p["tread_r1"] * math.radians(p["step_deg"]))
    m.metric("pitch_walking_line_deg", math.degrees(math.atan2(rise, going)))
    m.metric("clear_width_mm", (R - p["rail_r"]) - col_r)
    m.metric("total_rotation_deg", n * p["step_deg"])
    m.metric("headroom_min_mm", min(heads) if heads else float("nan"))


if __name__ == "__main__":
    rhx.model(PARAMS, build, validate, views=VIEWS, units=UNITS)
