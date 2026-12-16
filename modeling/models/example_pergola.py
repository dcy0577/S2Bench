#! python3
"""
MODEL       example_pergola                    (file: models/example_pergola.py)
INTENT      Timber pergola. 4 posts 150 x 150 x 2600 standing on z=0, post CENTRES on a
            3000 (X) x 4000 (Y) grid. Two main beams 75 wide x 250 deep run along Y on top of
            the posts (beam bottom = post top = 2600); each beam's outer face is flush with the
            outer face of the posts it sits on, so a beam covers the outer 75 x 150 half of each
            post top (that is the "full post-top contact" available to a 75-wide beam). Beams
            overhang 300 beyond the posts' outer faces (Y) at both ends. Nine rafters 50 wide x
            200 deep run along X, resting on top of both beams (rafter bottom = beam top = 2850),
            overhanging 250 beyond each beam's outer face. Rafters are evenly spaced at 500 c/c
            with their centres on the post grid lines y = 0 .. 4000 (end rafters sit directly
            above the posts). All joints are plain bearing contacts (no notches), so nothing
            overlaps.
FRAME       units mm | origin = ground point under the SW post centre | +Z up |
            +X = 3000 direction (rafter span) | +Y = 4000 direction (beam span).
ACCEPTANCE  (each line is mirrored by a check in validate())
  - closed solids; counts 4 posts, 2 beams, 9 rafters
  - posts 150 x 150 x 2600, centred on the grid, each standing on z=0
  - beams 75 x 4750 x 250, bottom at 2600, outer face flush with post outer faces,
    overhang 300 past the post outer faces at both ends
  - every beam rests on its 2 posts with face contact = 75 x 150 per post (and no other post)
  - rafters 50 x 3650 x 200, bottom at 2850, overhang 250 past each beam's outer face,
    evenly spaced 500 c/c, each rests on BOTH beams with face contact = 50 x 75 per beam
  - no interpenetration anywhere; one connected structure
  - overall bbox 3650 x 4750 x 3050, min (-325, -375, 0)
RUN         python tools/rh.py run models/example_pergola.py [--set key=value ...]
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
    grid_x=3000.0,         # mm, post centre spacing along X (rafter direction)
    grid_y=4000.0,         # mm, post centre spacing along Y (beam direction)
    post=150.0,            # mm, square post section
    post_h=2600.0,         # mm, post height (top of post)
    beam_w=75.0,           # mm, beam width (X)
    beam_d=250.0,          # mm, beam depth (Z)
    beam_overhang=300.0,   # mm, beam end beyond the posts' outer face (Y), each end
    n_rafters=9,           # count
    rafter_w=50.0,         # mm, rafter width (Y)
    rafter_d=200.0,        # mm, rafter depth (Z)
    rafter_overhang=250.0, # mm, rafter end beyond the beam's outer face (X), each side
)

VIEWS = ["iso_sw", "iso_ne", "top", "front", "right", "iso_sw:ghosted",
         "sec:x=-37.5", "sec:y=0"]


def box(x0, x1, y0, y1, z0, z1):
    return rg.Box(rg.Plane.WorldXY, rg.Interval(x0, x1), rg.Interval(y0, y1), rg.Interval(z0, z1)).ToBrep()


def layout(p):
    """Derived coordinates shared by build() and validate()."""
    P2 = p["post"] / 2.0
    GX, GY = p["grid_x"], p["grid_y"]
    d = dict()
    d["post_xy"] = [(0.0, 0.0), (GX, 0.0), (0.0, GY), (GX, GY)]   # SW, SE, NW, NE centres
    d["z_beam0"] = p["post_h"]
    d["z_beam1"] = p["post_h"] + p["beam_d"]
    d["z_raf1"] = d["z_beam1"] + p["rafter_d"]
    # beams: outer face flush with the post outer face
    d["beam_x"] = [(-P2, -P2 + p["beam_w"]),            # west beam on posts at x=0
                   (GX + P2 - p["beam_w"], GX + P2)]    # east beam on posts at x=GX
    d["beam_y"] = (-P2 - p["beam_overhang"], GY + P2 + p["beam_overhang"])
    d["raf_x"] = (-P2 - p["rafter_overhang"], GX + P2 + p["rafter_overhang"])
    n = p["n_rafters"]
    d["raf_yc"] = [GY * i / (n - 1) for i in range(n)]
    return d


# ---------------------------------------------------------------- geometry
def build(p, m):
    if p["n_rafters"] < 2:
        raise RuntimeError("need at least 2 rafters")
    d = layout(p)
    P2 = p["post"] / 2.0

    for (cx, cy) in d["post_xy"]:
        m.add("posts", box(cx - P2, cx + P2, cy - P2, cy + P2, 0.0, p["post_h"]), color=(120, 78, 40))

    y0, y1 = d["beam_y"]
    for (x0, x1) in d["beam_x"]:
        m.add("beams", box(x0, x1, y0, y1, d["z_beam0"], d["z_beam1"]), color=(31, 119, 180))

    rx0, rx1 = d["raf_x"]
    hw = p["rafter_w"] / 2.0
    for yc in d["raf_yc"]:
        m.add("rafters", box(rx0, rx1, yc - hw, yc + hw, d["z_beam1"], d["z_raf1"]), color=(214, 160, 60))

    m.metric("rafter_spacing_mm", p["grid_y"] / (p["n_rafters"] - 1))
    m.metric("beam_length_mm", y1 - y0)
    m.metric("rafter_length_mm", rx1 - rx0)
    m.metric("clear_height_under_beams_mm", p["post_h"])


# ---------------------------------------------------------------- acceptance
def validate(p, m, v):
    d = layout(p)
    P2 = p["post"] / 2.0
    GX, GY = p["grid_x"], p["grid_y"]
    ALL = ["posts", "beams", "rafters"]

    v.solid(ALL)
    v.count("posts", n=4)
    v.count("beams", n=2)
    v.count("rafters", n=p["n_rafters"])

    # posts
    posts = m.get("posts")
    for i, (g, (cx, cy)) in enumerate(zip(posts, d["post_xy"])):
        v.bbox(g, size=[p["post"], p["post"], p["post_h"]], min=[cx - P2, cy - P2, 0], tol=0.5,
               name="post %d 150x150x2600 centred on grid (%g,%g)" % (i, cx, cy))
        v.on_ground(g, z=0, name="post %d stands on z=0" % i)

    # beams
    beams = m.get("beams")
    beam_len = d["beam_y"][1] - d["beam_y"][0]
    for i, g in enumerate(beams):
        v.bbox(g, size=[p["beam_w"], beam_len, p["beam_d"]], min=[None, None, p["post_h"]], tol=0.5,
               name="beam %d 75 x %g x 250, bottom at post top" % (i, beam_len))
    bw, be = v.bbox_of(beams[0]), v.bbox_of(beams[1])
    v.approx("west beam outer face flush with west post outer face", bw.Min.X, -P2, tol=0.1)
    v.approx("east beam outer face flush with east post outer face", be.Max.X, GX + P2, tol=0.1)
    for i, g in enumerate(beams):
        bb = v.bbox_of(g)
        v.approx("beam %d south overhang past post face" % i, (-P2) - bb.Min.Y, p["beam_overhang"], tol=0.1)
        v.approx("beam %d north overhang past post face" % i, bb.Max.Y - (GY + P2), p["beam_overhang"], tol=0.1)

    # beam <-> post bearing: west beam on posts 0,2; east beam on posts 1,3
    bear_area = p["beam_w"] * p["post"]
    support = [(beams[0], (0, 2), (1, 3), "west"),
               (beams[1], (1, 3), (0, 2), "east")]
    for b, own, other, side in support:
        v.touching(b, [posts[j] for j in own], every_b=True, min_area=0.99 * bear_area,
                   name="%s beam bears on BOTH its posts %s with face contact" % (side, own))
        for j in own:
            v.approx("%s beam / post %d contact area = 75x150" % (side, j),
                     v.contact_area(b, posts[j]), bear_area, rel=0.01)
        for j in other:
            g = v.distance(b, posts[j])
            v.check("%s beam does not touch far post %d" % (side, j), g > 1.0, "gap %.1f" % g)

    # rafters
    rafters = m.get("rafters")
    raf_len = d["raf_x"][1] - d["raf_x"][0]
    for i, g in enumerate(rafters):
        v.bbox(g, size=[raf_len, p["rafter_w"], p["rafter_d"]], min=[None, None, d["z_beam1"]], tol=0.5,
               name="rafter %d %g x 50 x 200, bottom on beam top" % (i, raf_len))
        bb = v.bbox_of(g)
        v.approx("rafter %d west overhang past beam face" % i, bw.Min.X - bb.Min.X, p["rafter_overhang"], tol=0.1)
        v.approx("rafter %d east overhang past beam face" % i, bb.Max.X - be.Max.X, p["rafter_overhang"], tol=0.1)
    yc = [v.bbox_of(g).Center.Y for g in rafters]
    yc.sort()
    gaps = [b - a for a, b in zip(yc, yc[1:])]
    spacing = GY / (p["n_rafters"] - 1)
    v.check("rafters evenly spaced at %g c/c" % spacing, all(abs(g - spacing) < 0.1 for g in gaps),
            "c/c gaps: %s" % [round(g, 2) for g in gaps])
    v.approx("first rafter centred on south grid line", yc[0], 0.0, tol=0.1)
    v.approx("last rafter centred on north grid line", yc[-1], GY, tol=0.1)

    raf_area = p["rafter_w"] * p["beam_w"]
    v.touching("rafters", "beams", every_b=True, min_area=0.99 * raf_area,
               name="every rafter rests on BOTH beams with face contact (>= 50x75)")
    for i, g in enumerate(rafters):
        for j, b in enumerate(beams):
            v.approx("rafter %d / beam %d contact area = 50x75" % (i, j), v.contact_area(g, b), raf_area, rel=0.01)
    v.check("rafters do not touch posts", v.distance("rafters", "posts") > 1.0,
            "min gap %.1f" % v.distance("rafters", "posts"))

    # whole structure
    v.no_clash(ALL, name="no interpenetration anywhere (contact faces only)")
    v.connected(name="one connected structure")
    v.on_ground(z=0)
    v.bbox(ALL, size=[raf_len, beam_len, d["z_raf1"]], min=[d["raf_x"][0], d["beam_y"][0], 0], tol=0.5,
           name="overall bbox %g x %g x %g" % (raf_len, beam_len, d["z_raf1"]))


if __name__ == "__main__":
    rhx.model(PARAMS, build, validate, views=VIEWS, units=UNITS)
