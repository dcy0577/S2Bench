#! python3
"""Self-test for the Validator: a deliberately defective model.

Check names start with EXPECT PASS / EXPECT FAIL; `python tools/rh.py selftest` verifies
that every check's outcome matches its prefix (i.e. the checks really detect defects, and
don't flag correct geometry).
"""
import Rhino.Geometry as rg
import scriptcontext as sc

try:
    import rhx
except ImportError:
    import os
    import sys
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools", "rhino_side"))
    import rhx

PARAMS = dict(gap=3.0, size=100.0, label="A", flag=False)


def box(x0, x1, y0, y1, z0, z1):
    return rg.Box(rg.Plane.WorldXY, rg.Interval(x0, x1), rg.Interval(y0, y1), rg.Interval(z0, z1)).ToBrep()


def mbox(x0, x1, y0, y1, z0, z1):
    return rg.Mesh.CreateFromBox(rg.Box(rg.Plane.WorldXY, rg.Interval(x0, x1), rg.Interval(y0, y1),
                                        rg.Interval(z0, z1)), 1, 1, 1)


def build(p, m):
    s = p["size"]
    m.add("base", box(0, s, 0, s, 0, 20), semantic="slab")
    m.add("post", box(40, 60, 40, 60, 20 + p["gap"], 120), semantic="column")  # 3 mm gap above base
    m.add("intruder", box(50, 90, 50, 90, 10, 60), semantic="furniture")       # overlaps base and post
    m.add("floater", box(300, 320, 0, 20, 200, 220))                 # detached
    srf = rg.Brep.CreateFromCornerPoints(rg.Point3d(0, 0, 150), rg.Point3d(100, 0, 150),
                                         rg.Point3d(100, 100, 150), 0.001)
    m.add("sheet", srf)                                              # open brep, floating
    m.add("nested_outer", box(500, 600, 0, 100, 0, 100))
    m.add("nested_inner", box(520, 540, 20, 40, 20, 40))             # fully inside outer
    m.add("stack_a", box(700, 800, 0, 100, 0, 50))
    m.add("stack_b", box(700, 800, 0, 100, 50, 100))                 # face-to-face contact
    m.add("stack_c", box(800, 850, 100, 110, 0, 10))                 # touches stack_a along an edge only
    # crossing closed meshes (plus sign): no vertex of one lies inside the other
    m.add("mesh_x", mbox(900, 1100, 90, 110, 0, 20))
    m.add("mesh_y", mbox(990, 1010, 0, 200, 0, 20))
    # a curve passing through a solid, and one lying on its top face
    m.add("block", box(1200, 1300, 0, 100, 0, 100))
    m.add("rod", rg.LineCurve(rg.Point3d(1150, 50, 50), rg.Point3d(1350, 50, 50)))
    m.add("ruler", rg.LineCurve(rg.Point3d(1210, 50, 100), rg.Point3d(1290, 50, 100)))
    # open surface lying on a solid (contact only) vs. cutting through it
    m.add("deck", rg.Brep.CreateFromCornerPoints(rg.Point3d(1200, 0, 100), rg.Point3d(1300, 0, 100),
                                                 rg.Point3d(1300, 100, 100), 0.001))
    m.add("blade", rg.Brep.CreateFromCornerPoints(rg.Point3d(1250, -50, -50), rg.Point3d(1250, 150, -50),
                                                  rg.Point3d(1250, 150, 150), 0.001))
    # mutate-and-re-add: the validator must see two distinct beams
    beam = box(0, 100, 400, 420, 0, 20)
    m.add("beams", beam)
    beam.Translate(rg.Vector3d(0, 50, 0))
    m.add("beams", beam)
    # a rail between two posts (every_b)
    m.add("rail_posts", [box(0, 20, 600, 620, 0, 200), box(180, 200, 600, 620, 0, 200)])
    m.add("rail", box(20, 180, 600, 620, 150, 170))                  # touches both posts
    m.add("rail_short", box(20, 150, 600, 620, 100, 120))            # touches only the left post
    # shallow interpenetration of large members: a 6 m beam ending 2 mm inside a 3 m column
    m.add("column", box(2000, 2300, 0, 300, 0, 3000))
    m.add("beam_in", box(-3998, 2002, 50, 250, 2500, 2900))
    # a seat notched around a post: contact on two faces (multi-face contact area)
    m.add("seat", rg.Extrusion.Create(rg.PolylineCurve([rg.Point3d(3000, 0, 400), rg.Point3d(3400, 0, 400),
                                                        rg.Point3d(3400, 365, 400), rg.Point3d(3365, 365, 400),
                                                        rg.Point3d(3365, 400, 400), rg.Point3d(3000, 400, 400),
                                                        rg.Point3d(3000, 0, 400)]), -30, True).ToBrep())
    m.add("seat_post", box(3365, 3400, 365, 400, 0, 900))
    # a rod (curve) through a thin post, and an open mesh through a column
    m.add("thin_post", box(4000, 4050, 0, 50, 0, 1000))
    m.add("long_rod", rg.LineCurve(rg.Point3d(1000, 25, 500), rg.Point3d(7400, 25, 500)))
    pane = rg.Mesh()
    for pt in ((4500, -100, 300), (4500, 400, 300), (4500, 400, 600), (4500, -100, 600)):
        pane.Vertices.Add(*pt)
    pane.Faces.AddFace(0, 1, 2, 3)
    m.add("mesh_pane", pane)
    m.add("pane_col", box(4400, 4600, 0, 300, 0, 1000))
    # an open brep blade through a closed-mesh block
    m.add("mesh_block", mbox(5000, 5200, 0, 200, 0, 200))
    m.add("blade2", rg.Brep.CreateFromCornerPoints(rg.Point3d(5100, -50, -50), rg.Point3d(5100, 250, -50),
                                                   rg.Point3d(5100, 250, 250), 0.001))
    # a rail with an edge-touching neighbour sorted before its real face support
    m.add("ledger", box(6000, 6200, 0, 100, 100, 200))
    m.add("ledger_supports", [box(6200, 6300, 100, 200, 0, 100),      # edge contact only (sorts first)
                              box(6000, 6200, 0, 100, 0, 100)])       # full face contact underneath


def validate(p, m, v):
    # ---- defects that must be caught
    v.touching("post", "base", name="EXPECT FAIL: post touches base (3 mm gap)")
    v.no_clash("intruder", ["base", "post"], name="EXPECT FAIL: intruder overlaps base+post")
    v.no_clash("nested_inner", "nested_outer", name="EXPECT FAIL: nested solid is a clash")
    v.connected(name="EXPECT FAIL: model is one connected cluster")
    v.solid("sheet", name="EXPECT FAIL: open surface is not a solid")
    v.count("post", n=2, name="EXPECT FAIL: count")
    v.bbox("base", size=[100, 100, 25], name="EXPECT FAIL: bbox z")
    v.solid("missing_part", name="EXPECT FAIL: unknown part name")
    v.on_ground(ref="floater", name="EXPECT FAIL: floater on ground (ref= alias)")
    v.no_clash("mesh_x", "mesh_y", name="EXPECT FAIL: crossing closed meshes clash")
    v.no_clash("rod", "block", name="EXPECT FAIL: curve through a solid clashes")
    v.no_clash("blade", "block", name="EXPECT FAIL: surface cutting through a solid clashes")
    v.touching("rail_short", "rail_posts", every_b=True, name="EXPECT FAIL: short rail misses the right post")
    v.touching("stack_c", "stack_a", min_area=100, name="EXPECT FAIL: edge contact is not face contact")
    v.no_clash("beam_in", "column", name="EXPECT FAIL: beam ending 2 mm inside a column clashes")
    v.no_clash("long_rod", "thin_post", name="EXPECT FAIL: long curve through a thin post clashes")
    v.no_clash("mesh_pane", "pane_col", name="EXPECT FAIL: open mesh through a column clashes")
    v.no_clash("blade2", "mesh_block", name="EXPECT FAIL: surface through a closed mesh clashes")
    v.no_clash("beams", name="EXPECT PASS: re-added translated beam does not clash with the first")
    v.touching("seat_post", "seat", min_area=2000, name="EXPECT PASS: notched seat touches post on 2 faces")
    v.approx("EXPECT PASS: notch contact area = 2 x 35x30", v.contact_area("seat_post", "seat"), 2 * 35 * 30, tol=1)
    v.touching("ledger", "ledger_supports", min_area=10000,
               name="EXPECT PASS: face support found past an edge-contact neighbour")
    # ---- correct geometry that must pass
    v.approx("EXPECT PASS: measured gap == 3", v.distance("post", "base"), p["gap"], tol=0.01)
    v.touching("intruder", "base", name="EXPECT PASS: intersecting counts as touching")
    v.no_clash("post", "base", name="EXPECT PASS: separated parts don't clash")
    v.touching("stack_b", "stack_a", name="EXPECT PASS: face contact is touching")
    v.touching("stack_b", "stack_a", min_area=9000, name="EXPECT PASS: face contact area 100x100")
    v.no_clash("stack_b", "stack_a", name="EXPECT PASS: face contact is not a clash")
    v.connected(["stack_a", "stack_b"], name="EXPECT PASS: stacked pair is connected")
    v.touching("mesh_x", "mesh_y", name="EXPECT PASS: crossing meshes touch")
    v.touching("rod", "block", name="EXPECT PASS: curve through a solid touches it")
    v.no_clash("ruler", "block", name="EXPECT PASS: curve lying on a face is not a clash")
    v.no_clash("deck", "block", name="EXPECT PASS: surface lying on a solid is not a clash")
    v.touching("deck", "block", name="EXPECT PASS: surface lying on a solid touches it")
    v.touching("rail", "rail_posts", every_b=True, name="EXPECT PASS: rail touches both posts")
    v.count("beams", n=2, name="EXPECT PASS: two beams")
    v.check("EXPECT PASS: beams are distinct snapshots",
            abs(v.bbox_of("beams[1]").Min.Y - v.bbox_of("beams[0]").Min.Y - 50) < 1e-6,
            "beams[0] y %s, beams[1] y %s" % (v.bbox_of("beams[0]").Min.Y, v.bbox_of("beams[1]").Min.Y))
    v.solid(["base", "post", "nested_outer"], name="EXPECT PASS: boxes are solids")
    v.solid(ref="mesh_x", name="EXPECT PASS: closed mesh is a solid (ref= alias)")
    v.on_ground("base", name="EXPECT PASS: base on ground")
    v.volume("base", 100 * 100 * 20, name="EXPECT PASS: base volume")
    v.check("EXPECT PASS: str param stays str", isinstance(p["label"], str), repr(p["label"]))
    # ---- semantic classes
    vocab = rhx.load_classes({"classes": [{"name": "slab"}, "column", "wall"], "ignore": ["furniture"]})
    v.check("EXPECT PASS: class specification loads in order", vocab == ["slab", "column", "wall"], repr(vocab))
    v.semantic(["base", "post"], classes=vocab, name="EXPECT PASS: labelled parts carry vocabulary classes")
    v.semantic("intruder", classes=vocab, name="EXPECT FAIL: class outside the vocabulary")
    v.semantic("floater", classes=vocab, name="EXPECT FAIL: component without a semantic class")
    obj = sc.doc.Objects.FindId(m.ids["base"][0])
    v.check("EXPECT PASS: class stored as object user text",
            obj is not None and obj.Attributes.GetUserString(rhx.TAG_CLASS) == "slab",
            repr(obj.Attributes.GetUserString(rhx.TAG_CLASS) if obj else None))


if __name__ == "__main__":
    rhx.model(PARAMS, build, validate, views=["iso_sw", "front", "iso_sw:xray"])
