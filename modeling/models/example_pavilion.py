#! python3
"""
MODEL       example_pavilion                    (file: models/example_pavilion.py)
INTENT      Reference example for the rhx loop: a column-and-beam pavilion on a ground slab
            with an overhanging flat roof and a rounded bench. Shows parts, layers, checks,
            custom metrics, labels and a section view.
FRAME       units mm | origin = slab corner (SW) | +Z up | +X = long side | +Y = short side
ACCEPTANCE
  - slab sits on the ground (z=0); all members are closed solids
  - n_x * n_y columns, each standing on the slab and carrying a beam
  - roof rests on the beams; beams do not interpenetrate columns or roof
  - clear height slab-top -> beam underside == col_height
  - one connected structure (no floating members); bench sits on the slab
RUN         python tools/rh.py run models/example_pavilion.py [--set n_x=4 --set overhang=900]
"""
import math

import Rhino.Geometry as rg

try:
    import rhx
except ImportError:
    import os
    import sys
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools", "rhino_side"))
    import rhx

UNITS = "Millimeters"

PARAMS = dict(
    span_x=6000.0,      # mm, slab length (X)
    span_y=4000.0,      # mm, slab width (Y)
    slab_t=250.0,       # mm, ground slab thickness
    n_x=3,              # columns along X
    n_y=2,              # columns along Y
    col=250.0,          # mm, square column side
    col_height=2800.0,  # mm, clear height slab top -> beam underside
    beam_h=350.0,       # mm, beam depth (beams run along X over each column row)
    roof_t=200.0,       # mm, roof slab thickness
    overhang=700.0,     # mm, roof overhang beyond the slab on every side
    bench_r=900.0,      # mm, bench inner arc radius (centre = slab centre)
    bench_depth=400.0,  # mm, bench seat depth (radial)
    bench_arc=120.0,    # degrees, bench arc span, centred on -Y
    bench_h=450.0,      # mm, bench height
)

VIEWS = ["iso_sw", "iso_ne", "top", "front", "sec:z=1500", "sec:y=2000@iso_sw"]


def box(x0, x1, y0, y1, z0, z1):
    return rg.Box(rg.Plane.WorldXY, rg.Interval(x0, x1), rg.Interval(y0, y1), rg.Interval(z0, z1)).ToBrep()


def grid(p):
    """Column centre coordinates: inset by half a column from the slab edge."""
    h = p["col"] / 2.0

    def axis(span, n):
        if n < 2:
            raise ValueError("need at least 2 columns per direction (got %d)" % n)
        return [h + i * (span - 2 * h) / (n - 1) for i in range(n)]

    return axis(p["span_x"], p["n_x"]), axis(p["span_y"], p["n_y"])


def build(p, m):
    X, Y, h = p["span_x"], p["span_y"], p["col"] / 2.0
    z_slab = p["slab_t"]
    z_col = z_slab + p["col_height"]
    z_beam = z_col + p["beam_h"]

    m.add("slab", box(0, X, 0, Y, 0, z_slab), color=(150, 150, 150))

    xs, ys = grid(p)
    for x in xs:
        for y in ys:
            m.add("columns", box(x - h, x + h, y - h, y + h, z_slab, z_col), color=(214, 39, 40))
    for y in ys:
        m.add("beams", box(xs[0] - h, xs[-1] + h, y - h, y + h, z_col, z_beam), color=(255, 127, 14))

    o = p["overhang"]
    m.add("roof", box(-o, X + o, -o, Y + o, z_beam, z_beam + p["roof_t"]), color=(31, 119, 180))

    # Bench: an arc band centred on -Y, extruded upward from the slab top.
    c = rg.Point3d(X / 2.0, Y / 2.0, z_slab)
    r0, r1 = p["bench_r"], p["bench_r"] + p["bench_depth"]
    a0, a1 = math.radians(270 - p["bench_arc"] / 2.0), math.radians(270 + p["bench_arc"] / 2.0)
    outer = rg.Arc(rg.Circle(rg.Plane(c, rg.Vector3d.ZAxis), r1), rg.Interval(a0, a1)).ToNurbsCurve()
    inner = rg.Arc(rg.Circle(rg.Plane(c, rg.Vector3d.ZAxis), r0), rg.Interval(a0, a1)).ToNurbsCurve()
    inner.Reverse()
    loop = rg.Curve.JoinCurves([outer, rg.LineCurve(outer.PointAtEnd, inner.PointAtStart), inner,
                                rg.LineCurve(inner.PointAtEnd, outer.PointAtStart)])
    if not loop or not loop[0].IsClosed:
        raise RuntimeError("bench outline did not close")
    bench = rg.Extrusion.Create(loop[0], p["bench_h"], True)
    if bench is None:
        raise RuntimeError("bench extrusion failed")
    bench = bench.ToBrep()
    if bench.GetBoundingBox(True).Min.Z < z_slab - 1e-6:   # Extrusion.Create may extrude along -Z
        bench.Translate(rg.Vector3d(0, 0, p["bench_h"]))
    m.add("bench", bench, color=(44, 160, 44))

    m.label("clear h = %d" % p["col_height"], (xs[0], ys[0] - 600, z_slab + p["col_height"] / 2))
    m.metric("roof_area_m2", (X + 2 * o) * (Y + 2 * o) / 1e6)
    m.metric("covered_floor_m2", X * Y / 1e6)


def validate(p, m, v):
    v.on_ground("slab")
    v.solid(["slab", "columns", "beams", "roof", "bench"])
    v.count("columns", n=p["n_x"] * p["n_y"])
    full = p["col"] ** 2 * 0.99   # a column bears with its whole end face, not an edge
    v.touching("columns", "slab", min_area=full, name="every column stands on the slab (full face)")
    v.touching("columns", "beams", min_area=full, name="every column carries a beam (full face)")
    v.touching("beams", "roof", name="roof rests on every beam")
    v.no_clash(["columns", "roof"], "beams", name="beams don't interpenetrate columns/roof")
    v.touching("bench", "slab", name="bench sits on the slab")
    v.no_clash("bench", "columns", name="bench clear of columns")
    v.connected(name="one connected structure")
    slab_top = v.bbox_of("slab").Max.Z
    beam_bot = v.bbox_of("beams").Min.Z
    v.approx("clear height", beam_bot - slab_top, p["col_height"], tol=0.5)
    o = p["overhang"]
    v.bbox("roof", size=[p["span_x"] + 2 * o, p["span_y"] + 2 * o, p["roof_t"]], tol=0.5)


if __name__ == "__main__":
    rhx.model(PARAMS, build, validate, views=VIEWS, units=UNITS)
