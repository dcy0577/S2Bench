#! python3
"""
MODEL       example_house                       (file: models/example_house.py)
INTENT      Shell of a small two-storey house: ground slab, two storeys of 300 mm perimeter
            walls with door/window openings cut by boolean difference, first-floor slab with a
            stair opening, flat roof slab, and an interior straight stair (separate treads
            housed between two stringers) from ground floor to first floor.
            Platform-style stacking: every slab spans the full footprint, walls of a storey
            stand on the slab below and carry the slab above.
FRAME       units mm | origin = outer SW corner of the footprint at ground (z=0) | +Z up
            | +X = along the front (8000) | +Y = into the house (6000); front facade = y=0 (-Y side)
            | left side wall = x=0, right side wall = x=8000, back wall = y=6000
LEVELS      ground slab 0..250 (GF FFL 250) | GF walls 250..3000 | FF slab 3000..3250 (FF FFL 3250)
            | FF walls 3250..5950 | roof slab 5950..6250.  storey height = FFL to FFL = 3000.
ACCEPTANCE
  - house stands on z=0; every part is a closed solid; all parts form one connected assembly
  - footprint 8000 x 6000; storey heights FFL->FFL = 3000; slab/roof thicknesses as given
  - walls: one closed solid per storey; volume = ring volume - sum(openings) (holes are real),
    and a ray through the centre of every opening passes without hitting the wall
  - GF: door 1000x2200 at front, 2 front windows 1200x1400 sill 900, 1 window per side wall
  - FF: 2 front windows 1200x1400 sill 900, 1 window per side wall
  - stair: rise <= 190, going >= 250, all risers equal (incl. first and last), treads are
    separate solids touching the stringers, stringers stand on the GF slab and meet the FF slab
  - stair parts do not clash with slabs/walls/roof; stair passes through the FF slab opening
    with >= 2000 mm headroom (vertical, above the pitch line) wherever slab is above it
RUN         python tools/rh.py run models/example_house.py [--set key=value ...]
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
    length=8000.0,        # mm, footprint X (front width)
    depth=6000.0,         # mm, footprint Y
    wall_t=300.0,         # mm, wall thickness
    storey_h=3000.0,      # mm, FFL to FFL
    slab_t=250.0,         # mm, ground and first-floor slab thickness
    roof_t=300.0,         # mm, flat roof slab thickness
    door_w=1000.0,        # mm
    door_h=2200.0,        # mm
    door_cx=4000.0,       # mm, door centre along X (front wall)
    win_w=1200.0,         # mm
    win_h=1400.0,         # mm
    win_sill=900.0,       # mm, above the storey's FFL
    win_front_cx1=1600.0, # mm, centre of front window 1 along X
    win_front_cx2=6400.0, # mm, centre of front window 2 along X
    win_side_cy=3000.0,   # mm, centre of side windows along Y
    stair_w=1000.0,       # mm, overall stair width incl. stringers
    stair_x0=1500.0,      # mm, X of the first riser (stair rises toward +X along the back wall)
    stair_wall_gap=0.0,   # mm, gap between outer stringer and back wall inner face
    going=270.0,          # mm, tread going
    max_rise=190.0,       # mm, max allowed riser height
    min_going=250.0,      # mm, min allowed going
    tread_t=50.0,         # mm, tread plate thickness
    stringer_t=50.0,      # mm, stringer thickness
    stringer_up=50.0,     # mm, stringer top edge above the pitch line (vertical)
    stringer_dn=300.0,    # mm, stringer bottom edge below the pitch line (vertical)
    headroom=2000.0,      # mm, min vertical clearance above pitch line
    opening_clear=50.0,   # mm, slab opening clearance beyond the open stair side
    opening_x0_offset=0.0,# mm, shift of the slab-opening start (+ = shorter; negative tests only)
    cut_ext=1.0,          # mm, boolean cutters overshoot the faces they cut
)

# Plan cuts through the window zone of each storey (GF windows z 1150..2550, FF 4150..5550);
# ortho plan cuts don't show sill-height openings well (no cut capping), so each plan cut also
# gets a 3D @iso_sw variant (iso_ne hides the stair opening behind the back wall).
VIEWS = ["iso_sw", "iso_ne", "front", "right", "sec:z=1500", "sec:z=1500@iso_sw",
         "sec:z=4500@iso_sw", "sec:y=5200", "sec:y=5200@iso_sw"]


# ---------------------------------------------------------------- derived layout
def levels(p):
    ffl0 = p["slab_t"]                       # GF finished floor (top of ground slab)
    ffl1 = ffl0 + p["storey_h"]              # FF finished floor
    ff_slab_bot = ffl1 - p["slab_t"]
    roof_bot = ffl1 + p["storey_h"] - p["roof_t"]
    return dict(ffl0=ffl0, ffl1=ffl1, ff_slab_bot=ff_slab_bot, roof_bot=roof_bot,
                roof_top=roof_bot + p["roof_t"])


def openings(p, storey):
    """List of (kind, wall, centre_along_wall, width, height, sill_above_ffl)."""
    o = []
    if storey == 0:
        o.append(("door", "front", p["door_cx"], p["door_w"], p["door_h"], 0.0))
    for cx in (p["win_front_cx1"], p["win_front_cx2"]):
        o.append(("window", "front", cx, p["win_w"], p["win_h"], p["win_sill"]))
    o.append(("window", "left", p["win_side_cy"], p["win_w"], p["win_h"], p["win_sill"]))
    o.append(("window", "right", p["win_side_cy"], p["win_w"], p["win_h"], p["win_sill"]))
    return o


def stair_layout(p):
    lv = levels(p)
    total = lv["ffl1"] - lv["ffl0"]
    n_risers = int(math.ceil(total / p["max_rise"] - 1e-9))
    rise = total / n_risers
    n_treads = n_risers - 1
    g = p["going"]
    x0 = p["stair_x0"]
    x_end = x0 + n_treads * g                       # last riser = FF slab opening edge
    y1 = p["depth"] - p["wall_t"] - p["stair_wall_gap"]
    y0 = y1 - p["stair_w"]
    slope = rise / g
    # pitch line through the nosings: z = ffl0 + rise + (x - x0) * slope
    # slab opening must start where the pitch line is 'headroom' below the FF slab underside
    x_open0 = x0 + (lv["ff_slab_bot"] - p["headroom"] - lv["ffl0"] - rise) / slope
    x_open0 = math.floor(x_open0 / 10.0) * 10.0 + p["opening_x0_offset"]
    return dict(n_risers=n_risers, rise=rise, n_treads=n_treads, x0=x0, x_end=x_end,
                y0=y0, y1=y1, slope=slope, x_open0=x_open0,
                oy0=y0 - p["opening_clear"], oy1=y1)


def box(x0, x1, y0, y1, z0, z1):
    return rg.Box(rg.Plane.WorldXY, rg.Interval(x0, x1), rg.Interval(y0, y1), rg.Interval(z0, z1)).ToBrep()


def opening_cutter(p, wall, c, w, h, z_bottom, extend_below):
    L, D, t, e = p["length"], p["depth"], p["wall_t"], p["cut_ext"]
    z0 = z_bottom - (e if extend_below else 0.0)
    z1 = z_bottom + h
    if wall == "front":
        return box(c - w / 2, c + w / 2, -e, t + e, z0, z1)
    if wall == "back":
        return box(c - w / 2, c + w / 2, D - t - e, D + e, z0, z1)
    if wall == "left":
        return box(-e, t + e, c - w / 2, c + w / 2, z0, z1)
    if wall == "right":
        return box(L - t - e, L + e, c - w / 2, c + w / 2, z0, z1)
    raise ValueError("unknown wall " + wall)


def wall_ring(p, z0, z1, tol):
    L, D, t, e = p["length"], p["depth"], p["wall_t"], p["cut_ext"]
    outer = box(0, L, 0, D, z0, z1)
    inner = box(t, L - t, t, D - t, z0 - e, z1 + e)
    res = rg.Brep.CreateBooleanDifference(outer, inner, tol)
    if not res or len(res) != 1:
        raise RuntimeError("wall ring boolean failed: %r" % (None if res is None else len(res)))
    return res[0]


def solid_from_xz_profile(pts_xz, y, thickness, tol):
    pl = rg.Polyline([rg.Point3d(x, y, z) for (x, z) in pts_xz] + [rg.Point3d(pts_xz[0][0], y, pts_xz[0][1])])
    crv = pl.ToNurbsCurve()
    if not crv.IsClosed:
        raise RuntimeError("stringer profile not closed")
    srf = rg.Surface.CreateExtrusion(crv, rg.Vector3d(0, thickness, 0))
    if srf is None:
        raise RuntimeError("stringer extrusion failed")
    b = srf.ToBrep().CapPlanarHoles(tol)
    if b is None or not b.IsSolid:
        raise RuntimeError("stringer capping failed")
    if b.SolidOrientation == rg.BrepSolidOrientation.Inward:
        b.Flip()
    return b


# ---------------------------------------------------------------- geometry
def build(p, m):
    L, D = p["length"], p["depth"]
    lv = levels(p)
    st = stair_layout(p)

    # slabs
    m.add("slab_ground", box(0, L, 0, D, 0, lv["ffl0"]), color=(140, 140, 140))
    ff = box(0, L, 0, D, lv["ff_slab_bot"], lv["ffl1"])
    e = p["cut_ext"]
    hole = box(st["x_open0"], st["x_end"], st["oy0"], st["oy1"], lv["ff_slab_bot"] - e, lv["ffl1"] + e)
    res = rg.Brep.CreateBooleanDifference(ff, hole, m.tol)
    if not res or len(res) != 1:
        raise RuntimeError("FF slab stair opening boolean failed")
    m.add("slab_first", res[0], color=(175, 175, 175))
    m.add("roof", box(0, L, 0, D, lv["roof_bot"], lv["roof_top"]), color=(31, 119, 180))

    # walls with openings, one solid per storey
    for storey, (part, z0, z1, col) in enumerate([
            ("walls_gf", lv["ffl0"], lv["ff_slab_bot"], (222, 184, 135)),
            ("walls_ff", lv["ffl1"], lv["roof_bot"], (205, 133, 63))]):
        wall = wall_ring(p, z0, z1, m.tol)
        cutters = [opening_cutter(p, wall_side, c, w, h, z0 + sill, sill == 0.0)
                   for (_k, wall_side, c, w, h, sill) in openings(p, storey)]
        res = rg.Brep.CreateBooleanDifference([wall], cutters, m.tol)
        if not res or len(res) != 1:
            raise RuntimeError("%s opening booleans failed: %r" % (part, None if res is None else len(res)))
        m.add(part, res[0], color=col)

    # stair: treads between two stringers
    r, g, s = st["rise"], p["going"], st["slope"]
    x0, x_end, y0, y1 = st["x0"], st["x_end"], st["y0"], st["y1"]
    sw = p["stringer_t"]
    for i in range(1, st["n_treads"] + 1):
        z_top = lv["ffl0"] + i * r
        m.add("treads", box(x0 + (i - 1) * g, x0 + i * g, y0 + sw, y1 - sw, z_top - p["tread_t"], z_top),
              color=(214, 39, 40))

    up, dn = p["stringer_up"], p["stringer_dn"]
    z_pitch0 = lv["ffl0"] + r                       # pitch line z at x0
    x_toe = x0 - (r + up) / s                       # top edge meets the GF floor
    x_heel = x0 + (dn - r) / s                      # bottom edge meets the GF floor
    z_bot_end = z_pitch0 + (x_end - x0) * s - dn    # bottom edge at the slab edge
    x_top_cap = x0 + (lv["ffl1"] - z_pitch0 - up) / s
    prof = [(x_toe, lv["ffl0"]), (x_heel, lv["ffl0"]), (x_end, z_bot_end), (x_end, lv["ffl1"]),
            (x_top_cap, lv["ffl1"])]
    for ys in (y0, y1 - sw):
        m.add("stringers", solid_from_xz_profile(prof, ys, sw, m.tol), color=(255, 127, 14))

    m.label("UP", (x0 + 2 * g, (y0 + y1) / 2, lv["ffl0"] + 3 * r + 100))
    m.label("door", (p["door_cx"], 0, lv["ffl0"] + p["door_h"] / 2))
    m.label("FF +%d" % lv["ffl1"], (0, 0, lv["ffl1"]))

    m.metric("rise_mm", round(r, 2))
    m.metric("going_mm", g)
    m.metric("risers", st["n_risers"])
    m.metric("2R+G_mm", round(2 * r + g, 1))
    m.metric("slab_opening_mm", "%d x %d" % (st["x_end"] - st["x_open0"], st["oy1"] - st["oy0"]))
    m.metric("gross_floor_area_m2", round(2 * L * D / 1e6, 2))


# ---------------------------------------------------------------- acceptance
def _ray_hits(brep, a, b, tol):
    ok, overlaps, pts = rg.Intersect.Intersection.CurveBrep(rg.LineCurve(a, b), brep, tol)
    hits = list(pts) if pts else []
    if overlaps:
        for c in overlaps:
            hits.append(c.PointAtStart)
    return hits


def validate(p, m, v):
    L, D, t = p["length"], p["depth"], p["wall_t"]
    lv = levels(p)
    st = stair_layout(p)
    all_parts = ["slab_ground", "slab_first", "roof", "walls_gf", "walls_ff", "treads", "stringers"]

    # global
    v.on_ground(None, z=0)
    v.solid(all_parts)
    v.connected()
    v.bbox(all_parts, size=[L, D, lv["roof_top"]], tol=0.5)
    v.count("walls_gf", n=1)
    v.count("walls_ff", n=1)

    # levels / thicknesses (measured)
    gs, fs, rf = v.bbox_of("slab_ground"), v.bbox_of("slab_first"), v.bbox_of("roof")
    v.approx("ground slab thickness", gs.Max.Z - gs.Min.Z, p["slab_t"], tol=0.1)
    v.approx("FF slab thickness", fs.Max.Z - fs.Min.Z, p["slab_t"], tol=0.1)
    v.approx("roof thickness", rf.Max.Z - rf.Min.Z, p["roof_t"], tol=0.1)
    v.approx("GF storey height (FFL->FFL)", fs.Max.Z - gs.Max.Z, p["storey_h"], tol=0.1)
    v.approx("FF storey height (FFL->roof top)", rf.Max.Z - fs.Max.Z, p["storey_h"], tol=0.1)
    v.touching("walls_gf", "slab_ground", name="GF walls stand on ground slab")
    v.touching("walls_gf", "slab_first", name="GF walls carry FF slab")
    v.touching("walls_ff", "slab_first", name="FF walls stand on FF slab")
    v.touching("walls_ff", "roof", name="FF walls carry roof")
    v.no_clash(all_parts, name="no part interpenetrates another")

    # walls: expected volume computed independently of the booleans
    ring_area = L * D - (L - 2 * t) * (D - 2 * t)
    for storey, part in enumerate(["walls_gf", "walls_ff"]):
        bb = v.bbox_of(part)
        h = bb.Max.Z - bb.Min.Z
        exp_h = p["storey_h"] - (p["slab_t"] if storey == 0 else p["roof_t"])
        v.approx("%s height" % part, h, exp_h, tol=0.1)
        ops = openings(p, storey)
        removed = sum(w * hh * t for (_k, _w, _c, w, hh, _s) in ops)
        v.volume(part, ring_area * exp_h - removed, rel=1e-5)
        v.bbox(part, size=[L, D, exp_h], tol=0.5)
        wall = m.get(part)[0]
        z0 = bb.Min.Z
        blocked = []
        for (kind, side, c, w, hh, sill) in ops:
            zc = z0 + sill + hh / 2
            if side == "front":
                a, b = rg.Point3d(c, -50, zc), rg.Point3d(c, t + 50, zc)
            elif side == "left":
                a, b = rg.Point3d(-50, c, zc), rg.Point3d(t + 50, c, zc)
            else:
                a, b = rg.Point3d(L + 50, c, zc), rg.Point3d(L - t - 50, c, zc)
            # also probe near the opening corners (25 mm inside the edges)
            probes = [(a, b)]
            for du in (-(w / 2 - 25), w / 2 - 25):
                for dz in (-(hh / 2 - 25), hh / 2 - 25):
                    if side == "front":
                        probes.append((rg.Point3d(c + du, -50, zc + dz), rg.Point3d(c + du, t + 50, zc + dz)))
                    elif side == "left":
                        probes.append((rg.Point3d(-50, c + du, zc + dz), rg.Point3d(t + 50, c + du, zc + dz)))
                    else:
                        probes.append((rg.Point3d(L + 50, c + du, zc + dz), rg.Point3d(L - t - 50, c + du, zc + dz)))
            if any(_ray_hits(wall, pa, pb, m.tol) for (pa, pb) in probes):
                blocked.append("%s %s@%d" % (kind, side, c))
            # and the wall must be solid just outside the opening (50 mm above the head)
            za = zc + hh / 2 + 50
            if side == "front":
                a2, b2 = rg.Point3d(c, -50, za), rg.Point3d(c, t + 50, za)
            elif side == "left":
                a2, b2 = rg.Point3d(-50, c, za), rg.Point3d(t + 50, c, za)
            else:
                a2, b2 = rg.Point3d(L + 50, c, za), rg.Point3d(L - t - 50, c, za)
            if za < bb.Max.Z and len(_ray_hits(wall, a2, b2, m.tol)) < 2:
                blocked.append("%s %s@%d: no wall above head" % (kind, side, c))
        v.check("%s: %d openings see-through, wall solid above heads" % (part, len(ops)),
                not blocked, "problems: %s" % blocked if blocked else "all clear")

    # FF slab opening volume
    open_area = (st["x_end"] - st["x_open0"]) * (st["oy1"] - st["oy0"])
    v.volume("slab_first", (L * D - open_area) * p["slab_t"], rel=1e-5)

    # stair
    v.between("rise", st["rise"], 0, p["max_rise"])
    v.between("going", p["going"], p["min_going"], 1e9)
    v.count("treads", n=st["n_treads"])
    v.count("stringers", n=2)
    tops = sorted(v.bbox_of(tr).Max.Z for tr in m.get("treads"))
    risers = [tops[0] - gs.Max.Z] + [b - a for a, b in zip(tops, tops[1:])] + [fs.Max.Z - tops[-1]]
    v.check("all %d risers equal and <= max_rise" % len(risers),
            max(risers) - min(risers) < 0.01 and max(risers) <= p["max_rise"] + 1e-6,
            "min %.2f max %.2f" % (min(risers), max(risers)))
    xs = sorted(v.bbox_of(tr).Min.X for tr in m.get("treads"))
    goings = [b - a for a, b in zip(xs, xs[1:])]
    v.check("all goings equal and >= min_going",
            max(goings) - min(goings) < 0.01 and min(goings) >= p["min_going"],
            "min %.2f max %.2f" % (min(goings), max(goings)))
    v.touching("treads", "stringers", name="every tread is held by a stringer")
    nboth = sum(1 for tr in m.get("treads")
                if all(v.distance(tr, sg) <= 10 * m.tol for sg in m.get("stringers")))
    v.check("every tread touches both stringers", nboth == st["n_treads"], "%d/%d" % (nboth, st["n_treads"]))
    v.touching("stringers", "slab_ground", name="stringers stand on ground slab")
    v.touching("stringers", "slab_first", name="stringers meet FF slab edge")
    v.no_clash(["treads", "stringers"], ["slab_ground", "slab_first", "walls_gf", "walls_ff", "roof"],
               name="stair clear of slabs/walls/roof")
    top_tread = max(m.get("treads"), key=lambda b: b.GetBoundingBox(True).Max.Z)
    v.touching(top_tread, "slab_first", name="top tread lands at the FF slab edge")

    # headroom above the pitch line, sampled every 25 mm along the stair at 3 widths.
    # CHECK FIX (run 2): sampling stops 1 mm before the arrival nosing x_end -- at x_end the pitch
    # line *is* FF floor level (it touches the slab edge), so 'headroom' there is meaningless and
    # the ray hit its own start point (clearance 0). Hits at the start point are ignored too.
    slab = m.get("slab_first")[0]
    worst = None
    x = st["x0"]
    xs_samp = []
    while x < st["x_end"] - 1.0:
        xs_samp.append(x)
        x += 25.0
    xs_samp.append(st["x_end"] - 1.0)
    for x in xs_samp:
        zp = lv["ffl0"] + st["rise"] + (x - st["x0"]) * st["slope"]
        for y in (st["y0"] + p["stringer_t"], (st["y0"] + st["y1"]) / 2, st["y1"] - p["stringer_t"]):
            hits = [h for h in _ray_hits(slab, rg.Point3d(x, y, zp), rg.Point3d(x, y, lv["ffl1"] + 10), m.tol)
                    if h.Z > zp + 10 * m.tol]
            if hits:
                clr = min(h.Z for h in hits) - zp
                if worst is None or clr < worst[0]:
                    worst = (clr, x, y)
    v.check("headroom >= %d above pitch line" % p["headroom"],
            worst is None or worst[0] >= p["headroom"] - 0.5,
            "min clearance %s" % ("none (fully open)" if worst is None else
                                  "%.1f at x=%.0f y=%.0f" % worst))
    m.metric("min_headroom_mm", None if worst is None else round(worst[0], 1))


if __name__ == "__main__":
    rhx.model(PARAMS, build, validate, views=VIEWS, units=UNITS)
