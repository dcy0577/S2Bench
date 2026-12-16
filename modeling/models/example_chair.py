#! python3
"""
MODEL       example_chair                       (file: models/example_chair.py)
INTENT      Dining chair. Seat 450 x 420 x 30 with its top at 450. Four 35 x 35 square legs:
            front legs stop under the seat (their top face carries the seat bottom); back legs
            run from the floor to 900 and the seat is notched 35 x 35 around them at its back
            corners (seat touches the back legs on the notch faces). Two horizontal back rails
            (60 tall, 20 deep) butt against the inner faces of the back legs. Four 20 x 20
            stretchers, centreline at z=150, butt against the inner faces of the legs on all
            four sides. Joints are modelled as butt contacts (no tenons), so nothing overlaps.
FRAME       units mm | origin = floor under the seat's front-left corner | +Z up |
            +X = chair width (left -> right, seen from the front) | +Y = depth (front -> back);
            the sitter faces -Y, the back is at y = seat_d.
ACCEPTANCE  (each line is mirrored by a check in validate())
  - all members are closed solids; counts: 1 seat, 2 front legs, 2 back legs, 2 rails, 4 stretchers
  - seat 450 x 420 x 30, seat top at z=450; overall chair 450 x 420 x 900
  - legs 35 x 35 in plan; every leg stands on z=0; back legs reach 900, front legs end at seat bottom
  - every leg touches the seat
  - each back rail is 60 tall x 20 deep and touches BOTH back legs
  - each stretcher is 20 x 20, centred at z=150, and touches BOTH legs it connects
  - nothing interpenetrates (contact faces only); whole chair is one connected assembly
RUN         python tools/rh.py run models/example_chair.py [--set seat_h=460 ...]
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
    seat_w=450.0,        # mm, seat width (X)
    seat_d=420.0,        # mm, seat depth (Y)
    seat_t=30.0,         # mm, seat thickness
    seat_h=450.0,        # mm, height of the seat TOP above the floor
    leg=35.0,            # mm, square leg section
    back_h=900.0,        # mm, total chair height = top of the back legs
    rail_h=60.0,         # mm, back rail height (Z)
    rail_d=20.0,         # mm, back rail depth (Y)
    rail_top_gap=10.0,   # mm, upper rail top sits this far below the back-leg top
    rail_spacing=130.0,  # mm, vertical distance between the two rails' bottoms
    str_s=20.0,          # mm, stretcher square section
    str_z=150.0,         # mm, stretcher centreline height
)

VIEWS = ["iso_sw", "iso_ne", "front", "right", "sec:x=225", "sec:z=435", "iso_sw:ghosted"]


def box(x0, x1, y0, y1, z0, z1):
    return rg.Box(rg.Plane.WorldXY, rg.Interval(x0, x1), rg.Interval(y0, y1), rg.Interval(z0, z1)).ToBrep()


def frame(p):
    """Leg footprints: dict name -> (x0, x1, y0, y1)."""
    W, D, L = p["seat_w"], p["seat_d"], p["leg"]
    return dict(
        FL=(0.0, L, 0.0, L),
        FR=(W - L, W, 0.0, L),
        BL=(0.0, L, D - L, D),
        BR=(W - L, W, D - L, D),
    )


# ---------------------------------------------------------------- geometry
def build(p, m):
    W, D, T, L = p["seat_w"], p["seat_d"], p["seat_t"], p["leg"]
    z_top = p["seat_h"]
    z_bot = z_top - T
    legs = frame(p)

    # Seat: outline with 35 x 35 notches at the two back corners, extruded up by T.
    pts = [(0, 0), (W, 0), (W, D - L), (W - L, D - L), (W - L, D), (L, D), (L, D - L), (0, D - L), (0, 0)]
    poly = rg.PolylineCurve([rg.Point3d(x, y, z_bot) for x, y in pts])
    if not poly.IsClosed:
        raise RuntimeError("seat outline is not closed")
    ext = rg.Extrusion.Create(poly, T, True)
    if ext is None:
        raise RuntimeError("seat extrusion failed")
    seat = ext.ToBrep()
    bb = seat.GetBoundingBox(True)
    if bb.Min.Z < z_bot - 1e-6:  # Extrusion.Create may extrude along -Z
        seat.Translate(rg.Vector3d(0, 0, z_bot - bb.Min.Z))
    m.add("seat", seat, color=(196, 140, 80))

    # Legs: front legs floor -> seat bottom; back legs floor -> back_h.
    for k in ("FL", "FR"):
        x0, x1, y0, y1 = legs[k]
        m.add("front_legs", box(x0, x1, y0, y1, 0.0, z_bot), color=(140, 86, 40))
    for k in ("BL", "BR"):
        x0, x1, y0, y1 = legs[k]
        m.add("back_legs", box(x0, x1, y0, y1, 0.0, p["back_h"]), color=(110, 60, 30))

    # Back rails: between the inner faces of the back legs, centred in the leg depth.
    yc = D - L / 2.0
    ry0, ry1 = yc - p["rail_d"] / 2.0, yc + p["rail_d"] / 2.0
    z_r1 = p["back_h"] - p["rail_top_gap"] - p["rail_h"]
    for zb in (z_r1, z_r1 - p["rail_spacing"]):
        m.add("back_rails", box(L, W - L, ry0, ry1, zb, zb + p["rail_h"]), color=(31, 119, 180))

    # Stretchers: centreline at str_z, centred in the leg section, butting the leg inner faces.
    s2 = p["str_s"] / 2.0
    z0, z1 = p["str_z"] - s2, p["str_z"] + s2
    xl, xr = L / 2.0, W - L / 2.0          # leg centrelines in X
    yf, yb = L / 2.0, D - L / 2.0          # leg centrelines in Y
    m.add("stretchers", box(L, W - L, yf - s2, yf + s2, z0, z1), color=(44, 160, 44))       # front
    m.add("stretchers", box(L, W - L, yb - s2, yb + s2, z0, z1), color=(44, 160, 44))       # back
    m.add("stretchers", box(xl - s2, xl + s2, L, D - L, z0, z1), color=(44, 160, 44))       # left
    m.add("stretchers", box(xr - s2, xr + s2, L, D - L, z0, z1), color=(44, 160, 44))       # right

    # Label inside the chair's bbox (a label outside it inflates the sheet header bbox).
    m.label("seat top %d" % z_top, (W / 2.0, D / 2.0, z_top))
    m.metric("seat_area_m2", (W * D - 2 * L * L) / 1e6)
    m.metric("back_height_above_seat_mm", p["back_h"] - z_top)


# ---------------------------------------------------------------- acceptance
def validate(p, m, v):
    W, D, T, L = p["seat_w"], p["seat_d"], p["seat_t"], p["leg"]
    z_top = p["seat_h"]
    z_bot = z_top - T

    v.solid(["seat", "front_legs", "back_legs", "back_rails", "stretchers"])
    v.count("seat", n=1)
    v.count("front_legs", n=2)
    v.count("back_legs", n=2)
    v.count("back_rails", n=2)
    v.count("stretchers", n=4)

    # sizes
    v.bbox("seat", size=[W, D, T], min=[0, 0, z_bot], tol=0.5)
    v.approx("seat top height", v.bbox_of("seat").Max.Z, z_top, tol=0.5)
    v.bbox(["seat", "front_legs", "back_legs", "back_rails", "stretchers"],
           size=[W, D, p["back_h"]], min=[0, 0, 0], tol=0.5)
    for i, g in enumerate(m.get("front_legs")):
        v.bbox(g, size=[L, L, z_bot], min=[None, None, 0], tol=0.5, name="front leg %d 35x35, floor->seat bottom" % i)
    for i, g in enumerate(m.get("back_legs")):
        v.bbox(g, size=[L, L, p["back_h"]], min=[None, None, 0], tol=0.5, name="back leg %d 35x35, floor->900" % i)
    for i, g in enumerate(m.get("back_rails")):
        v.bbox(g, size=[W - 2 * L, p["rail_d"], p["rail_h"]], tol=0.5, name="back rail %d 60 tall x 20 deep" % i)
    for i, g in enumerate(m.get("stretchers")):
        bb = g.GetBoundingBox(True)
        dims = sorted([bb.Max.X - bb.Min.X, bb.Max.Y - bb.Min.Y])
        v.approx("stretcher %d section" % i, dims[0], p["str_s"], tol=0.5)
        v.approx("stretcher %d height (z of section)" % i, bb.Max.Z - bb.Min.Z, p["str_s"], tol=0.5)
        v.approx("stretcher %d centre z" % i, (bb.Min.Z + bb.Max.Z) / 2.0, p["str_z"], tol=0.5)

    # grounding
    v.on_ground(z=0)
    legs_all = m.get("front_legs") + m.get("back_legs")
    v.check("all 4 legs stand on z=0",
            all(abs(g.GetBoundingBox(True).Min.Z) < 0.01 for g in legs_all),
            "leg min z: %s" % [round(g.GetBoundingBox(True).Min.Z, 3) for g in legs_all])

    # joinery
    v.touching(["front_legs", "back_legs"], "seat", name="every leg touches the seat")
    bl, br = m.get("back_legs")
    for i, r in enumerate(m.get("back_rails")):
        v.touching(r, bl, name="back rail %d touches left back leg" % i)
        v.touching(r, br, name="back rail %d touches right back leg" % i)
    fl, fr = m.get("front_legs")
    pairs = [(fl, fr, "front"), (bl, br, "back"), (fl, bl, "left"), (fr, br, "right")]
    for s, (a, b, side) in zip(m.get("stretchers"), pairs):
        v.touching(s, a, name="%s stretcher touches leg A" % side)
        v.touching(s, b, name="%s stretcher touches leg B" % side)

    v.no_clash(["seat", "front_legs", "back_legs", "back_rails", "stretchers"],
               name="no interpenetration anywhere (contact faces only)")
    v.connected()


if __name__ == "__main__":
    rhx.model(PARAMS, build, validate, views=VIEWS, units=UNITS)
