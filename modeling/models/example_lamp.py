#! python3
# -*- coding: utf-8 -*-
"""
MODEL       example_lamp                       (file: models/example_lamp.py)
INTENT      Desk lamp (台灯) with Chinese part names:
              底座 base     round disc d=180, h=20, bottom on the table z=0
              立杆 pole     vertical cylinder d=16, 400 tall, standing on the base (z 20..420)
              灯罩 shade    conical OPEN lofted surface (no thickness), top radius 50, bottom radius
                            120, 150 tall; top rim 20 below the pole top (z=400), bottom rim z=250,
                            centred on the pole axis. The pole passes up through its top opening.
              支架 struts   3 thin radial rods (r=3) from the pole surface to the shade's inner
                            surface, just below the top rim -- the shade must hang on something to
                            be part of one connected assembly (not in the brief, added).
              灯泡 bulb     sphere r=35 inside the shade, clear of it, touching the pole.
              电线 cable    interpolated CURVE on the table (z=0) from the base edge straight-ish
                            outward 300 mm (ends at radius 90+300).
            CONFLICT in the brief: "bulb inside the shade" + "attached to the pole top (touching)".
            The pole top (z=420) is 20 ABOVE the shade's top rim and the pole runs through the
            middle of the shade, so a bulb inside the shade cannot touch the pole's top END face,
            and a bulb centred on the axis would swallow the pole. Interpretation used: the bulb
            hangs beside the UPPER part of the pole, tangent to the pole's side (centre 8+35 = 43
            from the axis, at z=bulb_z), as high as the shade clearance allows. The bulb is on +X,
            the struts at 60/180/300 deg, the cable leaves the base towards -Y (the back).
FRAME       units mm | origin = pole axis on the table | +Z up | +X = bulb side | -Y = cable side
ACCEPTANCE  (each line is mirrored by a check in validate())
  - base d=180 h=20 on z=0; pole d=16 x 400 on top of the base; base/pole/bulb/struts closed solids
  - pole stands on the base with full face contact (area = pi*8^2)
  - shade is ONE open lofted surface; rims r=50 at z=400 (pole top - 20) and r=120 at z=250,
    both centred on the pole axis
  - shade does not cut through the pole or the bulb
  - bulb r=35, fully inside the shade volume, >= bulb_clear_min from the shade, touches the pole,
    does not interpenetrate it
  - 3 struts, each touches the pole and the shade, none cuts the pole/bulb
  - cable is a curve (degree-3 interpolated), lies on z=0, starts on the base edge (touches the
    base, does not run through it), ends 300 mm outward of the base edge
  - everything except the cable is one connected assembly; lowest point z=0
RUN         python tools/rh.py run models/example_lamp.py [--set key=value ...]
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
    base_d=180.0,        # mm, base disc diameter
    base_h=20.0,         # mm, base disc height
    pole_d=16.0,         # mm, pole diameter
    pole_h=400.0,        # mm, pole length (stands on the base top)
    shade_r_top=50.0,    # mm, shade top rim radius
    shade_r_bot=120.0,   # mm, shade bottom rim radius
    shade_h=150.0,       # mm, shade height
    shade_drop=20.0,     # mm, shade top rim below the pole top
    bulb_r=35.0,         # mm, bulb radius
    bulb_z=315.0,        # mm, bulb centre height (bulb beside the pole, tangent to it)
    bulb_clear_min=3.0,  # mm, required gap bulb -> shade
    strut_r=3.0,         # mm, shade strut radius
    strut_drop=15.0,     # mm, strut axis below the shade top rim
    n_struts=3,          # number of shade struts
    cable_out=300.0,     # mm, cable runs this far outward from the base edge
)

VIEWS = ["iso_sw", "iso_ne", "top", "front", "right", "sec:y=0", "iso_sw:ghosted"]

PART_BASE, PART_POLE, PART_SHADE, PART_BULB, PART_STRUT, PART_CABLE = (
    u"底座", u"立杆", u"灯罩", u"灯泡", u"支架", u"电线")


# ---------------------------------------------------------------- helpers
def pole_top(p):
    return p["base_h"] + p["pole_h"]


def shade_z(p):
    """(z_bottom_rim, z_top_rim)"""
    zt = pole_top(p) - p["shade_drop"]
    return zt - p["shade_h"], zt


def shade_radius_at(p, z):
    zb, zt = shade_z(p)
    return p["shade_r_bot"] + (z - zb) / (zt - zb) * (p["shade_r_top"] - p["shade_r_bot"])


def frustum_solid(p, tol):
    """Closed solid with the shade as its side -- used to trim struts and to test 'inside'."""
    zb, zt = shade_z(p)
    side = shade_surface(p)
    caps = side.CapPlanarHoles(tol)
    if caps is None or not caps.IsSolid:
        raise RuntimeError("could not cap the shade into a frustum solid")
    if caps.SolidOrientation == rg.BrepSolidOrientation.Inward:
        caps.Flip()
    return caps


def shade_surface(p):
    zb, zt = shade_z(p)
    top = rg.Circle(rg.Plane(rg.Point3d(0, 0, zt), rg.Vector3d.ZAxis), p["shade_r_top"]).ToNurbsCurve()
    bot = rg.Circle(rg.Plane(rg.Point3d(0, 0, zb), rg.Vector3d.ZAxis), p["shade_r_bot"]).ToNurbsCurve()
    lofts = rg.Brep.CreateFromLoft([top, bot], rg.Point3d.Unset, rg.Point3d.Unset, rg.LoftType.Normal, False)
    if not lofts or len(lofts) != 1:
        raise RuntimeError("shade loft failed: %r" % (lofts,))
    return lofts[0]


def bulb_centre(p):
    return rg.Point3d(p["pole_d"] / 2.0 + p["bulb_r"], 0.0, p["bulb_z"])


def cable_points(p):
    """Start on the base bottom edge at -Y, wiggle a little, end cable_out further out."""
    R = p["base_d"] / 2.0
    L = p["cable_out"]
    return [rg.Point3d(0, -R, 0),
            rg.Point3d(12, -R - 0.25 * L, 0),
            rg.Point3d(-18, -R - 0.55 * L, 0),
            rg.Point3d(10, -R - 0.8 * L, 0),
            rg.Point3d(0, -R - L, 0)]


# ---------------------------------------------------------------- geometry
def build(p, m):
    R = p["base_d"] / 2.0
    r = p["pole_d"] / 2.0

    base = rg.Cylinder(rg.Circle(rg.Plane.WorldXY, R), p["base_h"]).ToBrep(True, True)
    m.add(PART_BASE, base, color=(90, 90, 100))

    pole = rg.Cylinder(rg.Circle(rg.Plane(rg.Point3d(0, 0, p["base_h"]), rg.Vector3d.ZAxis), r),
                       p["pole_h"]).ToBrep(True, True)
    m.add(PART_POLE, pole, color=(190, 190, 200))

    shade = shade_surface(p)
    m.add(PART_SHADE, shade, color=(230, 160, 40), open_ok=True)   # the brief asks for an open shade

    bulb = rg.Sphere(bulb_centre(p), p["bulb_r"]).ToBrep()
    m.add(PART_BULB, bulb, color=(250, 235, 120))

    # struts: raw rod from the axis outward past the shade, keep the part inside the frustum
    # (outer end face lies on the shade), then cut away what is inside the pole (inner end face
    # lies on the pole surface).
    frustum = frustum_solid(p, m.tol)
    zs = shade_z(p)[1] - p["strut_drop"]
    n = int(p["n_struts"])
    for i in range(n):
        a = math.radians(60.0 + i * 360.0 / n)
        d = rg.Vector3d(math.cos(a), math.sin(a), 0)
        raw = rg.Cylinder(rg.Circle(rg.Plane(rg.Point3d(0, 0, zs), d), p["strut_r"]),
                          p["shade_r_bot"] + 20.0).ToBrep(True, True)
        inside = rg.Brep.CreateBooleanIntersection(raw, frustum, m.tol)
        if not inside or len(inside) != 1:
            raise RuntimeError("strut %d: intersection with shade frustum failed: %r" % (i, inside))
        cut = rg.Brep.CreateBooleanDifference(inside[0], pole, m.tol)
        if not cut or len(cut) != 1:
            raise RuntimeError("strut %d: difference with pole failed: %r" % (i, cut))
        m.add(PART_STRUT, cut[0], color=(60, 60, 60))

    pts = cable_points(p)
    cable = rg.Curve.CreateInterpolatedCurve(pts, 3, rg.CurveKnotStyle.Chord,
                                             rg.Vector3d(0, -1, 0), rg.Vector3d(0, -1, 0))
    if cable is None:
        raise RuntimeError("cable interpolation failed")
    m.add(PART_CABLE, cable, color=(200, 30, 30))

    # labels kept off the pole axis / strut joints (the top view looks straight down the axis)
    # (inside the model bbox: labels outside it end up under the panel caption boxes)
    m.label(u"台灯 (桌面台灯)", (-105, -80, 0))
    m.label(u"电线 300mm", (60, -R - p["cable_out"], 0))
    m.label(u"灯泡", (p["shade_r_bot"] + 30, 0, p["bulb_z"]))


# ---------------------------------------------------------------- acceptance
def validate(p, m, v):
    R = p["base_d"] / 2.0
    r = p["pole_d"] / 2.0
    zb, zt = shade_z(p)
    assembly = [PART_BASE, PART_POLE, PART_SHADE, PART_BULB, PART_STRUT]

    v.solid([PART_BASE, PART_POLE, PART_BULB, PART_STRUT], name=u"底座/立杆/灯泡/支架 are closed solids")
    for part, n in ((PART_BASE, 1), (PART_POLE, 1), (PART_SHADE, 1), (PART_BULB, 1),
                    (PART_STRUT, int(p["n_struts"])), (PART_CABLE, 1)):
        v.count(part, n=n, name=u"%s count = %d" % (part, n))

    v.bbox(PART_BASE, size=[p["base_d"], p["base_d"], p["base_h"]], min=[-R, -R, 0], tol=0.05,
           name=u"底座 base d=180 h=20 on z=0, centred")
    v.bbox(PART_POLE, size=[p["pole_d"], p["pole_d"], p["pole_h"]], min=[-r, -r, p["base_h"]], tol=0.05,
           name=u"立杆 pole d=16 x 400 from the base top")
    v.touching(PART_POLE, PART_BASE, min_area=0.99 * math.pi * r * r,
               name=u"立杆 stands on 底座 with face contact (pi*8^2)")
    v.no_clash(PART_POLE, PART_BASE, name=u"立杆 does not sink into 底座")

    # shade: one open lofted surface, rims measured on its naked edges
    shade = m.get(PART_SHADE)[0]
    v.check(u"灯罩 is an open surface (no thickness)", (not shade.IsSolid) and shade.Faces.Count == 1,
            "IsSolid=%s faces=%d" % (shade.IsSolid, shade.Faces.Count))
    rims = []
    for e in shade.DuplicateNakedEdgeCurves(True, False):
        ok, c = e.TryGetCircle(m.tol)
        if ok:
            rims.append((round(c.Center.Z, 3), round(c.Radius, 3), round(c.Center.X, 3), round(c.Center.Y, 3)))
    rims.sort()
    exp = [(round(zb, 3), p["shade_r_bot"]), (round(zt, 3), p["shade_r_top"])]
    ok = len(rims) == 2 and all(abs(a[0] - b[0]) < 0.01 and abs(a[1] - b[1]) < 0.01 and abs(a[2]) < 0.01
                                and abs(a[3]) < 0.01 for a, b in zip(rims, exp))
    v.check(u"灯罩 rims: r=120 @ z=250, r=50 @ z=400 (pole top - 20), centred on the pole", ok,
            "rims (z, r, cx, cy) = %s, expected %s" % (rims, exp))

    v.no_clash(PART_SHADE, [PART_POLE, PART_BULB], name=u"灯罩 does not cut through 立杆 / 灯泡")

    # bulb
    v.bbox(PART_BULB, size=[2 * p["bulb_r"]] * 3, tol=0.05, name=u"灯泡 bulb r=35")
    gap = v.distance(PART_BULB, PART_SHADE)
    v.between(u"灯泡 clear of 灯罩 (gap mm)", gap, p["bulb_clear_min"], 1e9)
    frustum = frustum_solid(p, m.tol)
    c = bulb_centre(p)
    bb = v.bbox_of(PART_BULB)
    inside = frustum.IsPointInside(c, m.tol, True) and bb.Min.Z > zb and bb.Max.Z < zt
    v.check(u"灯泡 lies inside the 灯罩 volume", inside,
            "centre inside=%s, bulb z %.1f..%.1f vs shade z %.1f..%.1f" % (
                frustum.IsPointInside(c, m.tol, True), bb.Min.Z, bb.Max.Z, zb, zt))
    v.touching(PART_BULB, PART_POLE, name=u"灯泡 attached to 立杆 (touching)")
    v.no_clash(PART_BULB, PART_POLE, name=u"灯泡 does not interpenetrate 立杆")

    # struts
    v.touching(PART_STRUT, PART_POLE, name=u"every 支架 strut touches 立杆")
    v.touching(PART_STRUT, PART_SHADE, name=u"every 支架 strut reaches 灯罩")
    v.no_clash(PART_STRUT, [PART_POLE, PART_BULB], name=u"支架 struts don't cut 立杆 / 灯泡")
    v.no_clash(PART_SHADE, PART_STRUT, name=u"灯罩 not pierced by 支架")

    # cable
    cab = m.get(PART_CABLE)[0]
    is_curve = isinstance(cab, rg.Curve)
    v.check(u"电线 is a curve (degree-3 interpolated)", is_curve and cab.Degree == 3,
            "type=%s degree=%s" % (type(cab).__name__, getattr(cab, "Degree", None)))
    if is_curve:
        zs = [cab.PointAt(t).Z for t in cab.DivideByCount(200, True)]
        cbb = cab.GetBoundingBox(True)
        v.check(u"电线 lies on the table z=0", max(abs(z) for z in zs) < m.tol and abs(cbb.Min.Z) < m.tol
                and abs(cbb.Max.Z) < m.tol, "z range of 201 samples %.6f..%.6f" % (min(zs), max(zs)))
        s, e = cab.PointAtStart, cab.PointAtEnd
        v.approx(u"电线 starts on the 底座 edge (radius of start point)", math.hypot(s.X, s.Y), R, tol=0.01)
        v.approx(u"电线 runs 300 mm outward from the base edge", math.hypot(e.X, e.Y) - R, p["cable_out"], tol=0.01)
        m.metric(u"电线长度_mm", cab.GetLength())
    v.touching(PART_CABLE, PART_BASE, name=u"电线 touches 底座")
    v.no_clash(PART_CABLE, PART_BASE, name=u"电线 does not run through 底座")

    v.connected(assembly, name=u"底座+立杆+灯罩+灯泡+支架 form one connected assembly")
    v.on_ground(name=u"lowest point on the table z=0")

    m.metric(u"灯泡灯罩间隙_mm", gap)
    m.metric("shade_r_at_bulb_centre_mm", shade_radius_at(p, p["bulb_z"]))


if __name__ == "__main__":
    rhx.model(PARAMS, build, validate, views=VIEWS, units=UNITS)
