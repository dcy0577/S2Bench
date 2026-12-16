# Rhino CodeAct toolkit for Scan-to-BIM (rhx bridge)

You build an as-built model of a scanned structure in a **live Rhino 8**: you analyse the point cloud in host
Python, write Python model scripts that run *inside* Rhino, look at multi-angle screenshots of the result, and
check the model against the scan. Every Rhino action is one shell call, `python tools/rh.py <command>`. Rhino 8,
CPython **3.9** inside Rhino (RhinoCommon); host Python 3.10 (`python`) for everything outside Rhino.

```
you ──python tools/rh.py──> rhinocode CLI ──pipe──> Rhino 8 (script server)
 ^                                                     │ tools/rhino_side/rhx runs the job:
 └── text report (checks, metrics, errors) + PNGs <────┘ build → validate → measure → capture
 │
 └── host Python: read the cloud (laspy, open3d, ...), measure, compare the exported model with the scan
```

**Shell:** prefer Bash for rh.py. Windows PowerShell 5.1 strips double quotes inside arguments
(`exec 'rhx.find("part:x")'` arrives as `rhx.find(part:x)`); there, put code in a file (`exec -f cell.py`) and
use `--set k=v` / `--params-file`. Non-ASCII is fine in Bash arguments, heredocs and `-f` files.
**Timeouts:** rh.py waits up to `--timeout` (100 s default) for a job; for long jobs pass `--timeout N` and give
your shell call more time than that.

## 0. Start

```bash
python tools/rh.py status      # exit 0 = reachable; prints PID, doc, units, object count
python tools/rh.py info        # what is in the document (layers, rhx models, objects)
```
If `RHX_RHINO` is set in your environment, that Rhino instance is already running for you and every command
uses it. Otherwise `python tools/rh.py start` launches Rhino with its script server (~20 s).
If your instance crashed (`your Rhino instance (pid N) is gone`): `python tools/rh.py start --new`, then pass
`--rhino PID` (the new PID) on **every** later command.

## 1. The loop — follow it every time

The scan is the specification: every dimension comes from the points, and a component is right when it agrees
with its points within a tolerance you can state. Work like a surveyor building an as-built model.

1. **Read the data first** (host Python, §4). Extent, point count, spacing, noise; levels (floors, ceilings)
   from the Z histogram; the dominant directions in plan (walls rarely run along X and Y); which classes of
   `input/classes.json` occur. **Look** at the scan: render slices to PNGs (a plan band ~1–1.5 m above each
   floor, a ceiling view, wall elevations in a frame aligned with the walls) and `Read` them.
2. **Decompose.** List the components you see, each with its class and how you will measure it (a plane fitted
   to which points, opening edges from which profile). Note what the scan cannot show (occluded, outside the
   scanned area) and decide whether the data implies it.
3. **Measure, then script.** Derive every parameter from many points (median, robust plane fit, histogram
   peak), never from a single point. Copy `templates/model_template.py` → `models/<name>.py`: `PARAMS` hold the
   measured values, each with a comment saying how it was measured; `INTENT / FRAME / DATA / ACCEPTANCE` in the
   docstring. Write `validate` together with `build`: one named check per acceptance line that can be checked
   inside Rhino (solids, contacts, counts, clashes, classes).
4. **Run** `python tools/rh.py run models/<name>.py [--set key=value ...]` and read the text report. `ERROR` →
   fix the line it points to. `FAIL` → the geometry is wrong (fix the geometry). Never loosen or delete a check
   just to get green; if the check itself was wrong, write down why you changed it.
5. **Look — always.** `Read` the `sheet.png` printed under `images`, then look at the model **together with the
   cloud** (§4 "Cloud in Rhino": sections and close-ups with `--context`). Follow §7. If anything is ambiguous,
   open the full-size per-view PNGs or take a targeted shot instead of guessing.
6. **Compare with the scan** (§6), as far as the task's rules allow: `python tools/rh.py export work/export`
   writes exactly what will be submitted; in host Python, measure scan → model deviations per component,
   account for the points the model does not explain, and check that every component is supported by points.
7. **Iterate**, one change at a time. Re-running a script replaces that script's previous objects, so no manual
   cleanup is needed. Re-export and re-measure after each change that matters.
8. **Done** means: the run exits 0 (no error, all checks pass) with every warning explained; you have *looked*
   at ≥1 perspective, ≥2 orthographic views and a section, with the cloud; the model agrees with the scan as far
   as you could check it (deviations known per component, unexplained points accounted for); only the final
   model is in the document; the report says what you found. Add `--save` on a run to keep
   `runs/<id>/model.3dm`.

Exit codes of every command: `0` ok · `1` script error · `2` checks failed · `3` bridge problem
(not reachable, timeout, busy, cancelled, internal) · `4` usage error (bad command line).

## 2. Commands

| command | what it does |
|---|---|
| `status` | instance (PID, doc), busy state, ping |
| `start [--new]` | launch Rhino with its script server (only needed without `RHX_RHINO`, or after a crash) |
| `run SCRIPT [--set k=v] [--params-file F] [--views ...] [--context] [--no-shots] [--save]` | build → checks → metrics → screenshots (model isolated; `--context` keeps the rest visible, e.g. the cloud) |
| `exec "CODE"` / `exec -f cell.py` / `exec - <<'EOF'` | CodeAct cell inside Rhino, persistent namespace (§8) |
| `shot [--views ...] [--focus SPEC] [--isolate] [--zoom x,y,z,r] [--no-labels] [--mode M] [--size PX]` | screenshots of the current document |
| `export OUT_DIR [--classes F] [--tolerance-mm 1]` | the model **as it would be submitted now** → `OUT_DIR/geometry.obj` (one `o cNNNNN` per component, triangles, metres, Z up, input frame) + `OUT_DIR/submission.json` (id, name, class, layer, closed); classes checked against `input/classes.json` (a class outside it is exported as none) |
| `info [--objects] [--spec SPEC]` | document summary |
| `clear --script NAME` / `--spec SPEC` `[--purge-layers]` / `--all` | delete objects (one undo step) |
| `undo [--steps N]` | undo the last rhx job(s) |
| `save PATH.3dm` | write a copy of the document (doesn't change Rhino's current file; `rhino3dm` reads it in host Python) |
| `cmd "-_Command args ..."` | Rhino command macro (§10 rules); `--shot` to capture after; auto-Escape after 20 s |
| `log [-n 60]` | tail of Rhino's command-line history |
| `window` | screenshot Rhino's own UI windows — diagnose dialogs / stuck prompts |
| `esc` | press Escape in Rhino (cancels a command waiting for input) |

Common flags: `--rhino PID`, `--timeout S` (default 100), `--start-timeout S` (30), `--json` (raw
result), `-v` (all check details + per-check seconds, full logs), `--rhino-log` (Rhino's command line).
Values starting with `-` are fine (`--zoom -500,0,900,200`); `cmd -_Render` works as a single token.

**Object specs** (`--focus`, `--spec`, `rhx.find`): `all`, `sel`, `new`, `part:<glob>`,
`part:<name>[i]` (one item — objects are named `<part>[i]`, matching check labels), `script:<glob>`,
`layer:<glob>`, `name:<glob>`, `type:brep|curve|mesh|point|pointcloud|...`, `id:<≥6 chars of the GUID>`.
`part:`/`script:` match only objects rhx created. `new` = objects created since the start of the
last `run`/`exec`/`cmd` job. Empty patterns are rejected.

Relative paths in model scripts and exec cells are relative to this folder (the project root).

## 3. Writing model scripts

- Shape: `UNITS`, `PARAMS` dict → `build(p, m)` → `validate(p, m, v)` →
  `rhx.model(PARAMS, build, validate, views=VIEWS, units=UNITS, classes=CLASSES)` under
  `if __name__ == "__main__":`. Every dimension is a named param with a unit comment and where it was measured.
  `--set k=v` values are parsed by the type of the param's default (str stays str, `n=2.5` for an int param is
  an error, unknown keys are errors).
- **Units:** `units=` declares what the params are written in (`m`, `cm`, `mm`, `in`, `ft`, or a Rhino name such as
  `Meters`); an empty or rhx-only document is switched to it. Scan data is in metres: model in `m`.
- **Frame:** model in the input frame (no offset, rotation or scaling of the result). For a building that does
  not run along X/Y, build in a local frame (origin + axes along the main walls) and map every piece to world
  coordinates with one transform, e.g. `xf = rg.Transform.PlaneToPlane(rg.Plane.WorldXY, local_plane)`;
  `g.Transform(xf)` before `m.add`. Keep the frame parameters (origin, angle) in `PARAMS`.
- `build` uses **RhinoCommon only** (`import Rhino.Geometry as rg`): no `scriptcontext`/doc access,
  no `rhinoscriptsyntax`, no `RunScript`. Data measured in host Python goes in through `PARAMS`, or through
  a JSON file in the project that `build` reads (e.g. a list of openings: `json.load(open("work/openings.json"))`)
  — record that file's origin in the docstring.
- `m.add(part, geometry, color=(r,g,b), semantic="<class>")` puts geometry in the doc on layer
  `<model>::<part>`, named `<part>[i]`. One part per kind of component (`walls`, `doors`, `columns`), one item
  per component; distinct colours (rhx picks unused ones if you don't). Lists and value types (`rg.Box`,
  `rg.Sphere`, `rg.Line`, `rg.Point3d`, `rg.Circle`, ...) are accepted. rhx keeps a snapshot of what was added,
  so `b.Translate(...)` then `m.add` again is safe. `m.get(part)` returns the plain geometry list (snapshots,
  exactly what is in the doc).
- **Semantic classes:** pass the class specification as `rhx.model(..., classes="input/classes.json")` (also a list
  of names or `{"classes": [...]}`; relative paths: script folder, then project root) and give every component
  its class: `m.add("walls", brep, semantic="wall")`. An automatic check then fails for any component without a
  class or with one outside the vocabulary. The class is stored as object user text `rhx.class`; the report lists
  classes per part, and `result.json` → `components` is the manifest (name, part, index, id, semantic).
  Objects created outside a model script take the user text `scan2bim.class`
  (`o.Attributes.SetUserString("scan2bim.class", "wall")`, then `o.CommitChanges()`).
- **RhinoCommon reports failure by returning `None` or an empty array** (booleans, lofts, sweeps,
  offsets, joins, intersections). Check every such result and `raise RuntimeError("what failed")`;
  `m.add` raises on `None` too, so the traceback points at the right place.
- Python **3.9**: no `match`, no `X | Y` type unions, no 3.10+ stdlib. f-strings are fine. No numpy inside Rhino
  is guaranteed: do the numerics in host Python.
- `m.tol` = document absolute tolerance; `m.angle_tol` in radians.
- `m.label(text, point)` → TextDot in screenshots (excluded from checks, metrics, the export and the sheet's
  header bbox; drawn on top of geometry at constant screen size, so keep them inside the model's bbox and off
  the joints you need to inspect, or use `--no-labels`). `m.metric(name, value)` → custom metric. `print()` →
  report `stdout`.
- Intentionally open surfaces (a glass pane, a shade without thickness): `m.add(part, srf,
  open_ok=True)` — no open-brep warning for that part. Building components are normally closed solids.
- Shared helpers: `models/lib/*.py`, imported normally (`from lib import mylib`); re-loaded each run,
  and errors inside them are reported at the helper's own line.
- Doc state persists between runs; scripts must not depend on objects you created by hand.
- Generic RhinoCommon examples (furniture, a house with openings, a stair, a pavilion): `models/example_pavilion.py`,
  `models/example_chair.py` (joinery), `models/example_house.py` (openings, stair, sections),
  `models/example_spiral_stair.py` (helix, pipes, trim-to-touch), `models/example_pergola.py` (face-contact checks,
  close-ups), `models/example_lamp.py` (non-ASCII part names, open surface with `open_ok`, cable curve).

### Building components from measurements

- **Measured shape vs. component shape.** The points of a component also carry what is attached to it or stands
  in front of it (pipes, posts, signs, vegetation, furniture), noise, and the edges of occlusions. Model the
  component as it is built: regularise measured outlines and profiles into its design shape (straight segments,
  constant thicknesses, right angles, repetition and symmetry where the structure has them), and model
  attachments as their own components or leave them out. An outline that follows every bump of the points is
  rarely the shape of the component.
- **Walls:** a wall is the solid between its two faces. With one face scanned, take the measured face and a
  thickness you can justify (a second face across a door reveal, the other side of the wall, the step in a
  section); say which in the docstring. Extrude the plan outline (closed polyline: face line ± thickness) from
  the floor level to the ceiling or slab level.
- **Slabs / ceilings:** extrude the plan outline of the scanned area (concave hull or the wall lines) by the
  thickness; the top of a floor slab is the floor level, the underside of a ceiling is the ceiling level.
- **Openings:** find them as gaps in a wall's points (a 2D occupancy image of the wall face in its own u/z frame,
  or profiles along the wall); cut them with `rg.Brep.CreateBooleanDifference([wall], cutters, tol)` (cutters
  overshoot both faces by ≥1 mm) and model doors and windows as their own components inside the openings.
- **Columns, beams, equipment:** cluster the points that no wall/slab explains (§6), fit a box or a cylinder
  (PCA of the cluster) and check that the cluster really has that shape before you model it.

### Non-prismatic components

Ways to build a component that is not a prism, if you judge that it needs one (all calls run in Rhino 8):

- **Sections → loft:** closed outlines measured at several stations along an axis,
  `rg.Brep.CreateFromLoft(curves, rg.Point3d.Unset, rg.Point3d.Unset, rg.LoftType.Normal, False)[0]`, then
  `.CapPlanarHoles(tol)`. Outlines need the same point count, direction and start point, or the loft twists.
- **Profile → revolve:** rotationally symmetric parts,
  `rg.RevSurface.Create(profile, rg.Line(axis_start, axis_end)).ToBrep()` with the profile closed onto the axis.
- **Profile → sweep:** a constant cross-section along a run (a beam with haunches, a kerb, a handrail),
  `rg.Brep.CreateFromSweep(rail, profile, True, tol)[0]`, then `.CapPlanarHoles(tol)`.
- **Freeform surface → solid:** `rg.NurbsSurface.CreateFromPoints(pts, n_u, n_v, 3, 3)` from a grid of points,
  then `rg.Brep.CreateOffsetBrep(srf.ToBrep(), t, True, False, tol)[0][0]` for a solid of thickness t (check
  `IsSolid` and the side it grew to).
- **Mesh:** an `rg.Mesh` built from vertices and faces (`msh.Vertices.Add(x, y, z)`, `msh.Faces.AddFace(a, b,
  c)`, `msh.Normals.ComputeNormals()`, `msh.Compact()`), e.g. from a mesh made in host Python and written to a
  JSON file in `work/`; closed meshes count as solids.

### RhinoCommon recipes and traps

- .NET `out` parameters come back as tuples: `ok, t = crv.ClosestPoint(pt)`;
  `ok, curves, points = rg.Intersect.Intersection.BrepBrep(a, b, tol)`;
  `ok, overlap_curves, points = rg.Intersect.Intersection.CurveBrep(crv, brep, tol)`.
- `Brep` has no `.BoundingBox` property → `brep.GetBoundingBox(True)`.
- Prismatic solids: extrude a closed planar outline. `rg.Extrusion.Create(curve, h, True)` may go
  along −Z depending on curve orientation — check the bbox. When the direction must be explicit:
  `rg.Surface.CreateExtrusion(crv, rg.Vector3d(0, 0, h)).ToBrep().CapPlanarHoles(tol)`, then check
  `IsSolid` and `if b.SolidOrientation == rg.BrepSolidOrientation.Inward: b.Flip()`.
- Notches / butt joints: extrude a notched outline rather than boolean-subtracting (no coplanar faces).
- Openings: `rg.Brep.CreateBooleanDifference([wall], cutters, tol)` cuts many at once. Make cutters
  overshoot every face they pass through by ≥1 mm (coplanar/tangent faces make booleans return
  `None`). Don't union what can stay separate touching solids.
- Make a member end exactly on a curved part: overshoot it into the part, then
  `rg.Brep.CreateBooleanDifference(member, part, tol)` — the cut face lies on the part.
- Helix: `rg.NurbsCurve.CreateSpiral(axis_start, axis_dir, radius_point, pitch, turns, r0, r1)`
  (counter-clockwise about axis_dir, starts at radius_point). Pipe: `rg.Brep.CreatePipe(rail, r,
  False, rg.PipeCapMode.Flat, True, tol, m.angle_tol)` — its end caps are perpendicular to the rail,
  so measure pipe height away from the ends.
- Rotated copies: build one piece, then `g = piece.Duplicate(); g.Transform(rg.Transform.Rotation(a,
  rg.Vector3d.ZAxis, c))` — avoids arc intervals > 2π.
- Ray probes with `CurveBrep`: a line that starts exactly on a face reports a hit at its start;
  start probes a little off the surface or drop hits within tol of the start point.
- `face.PointAt(u, v)` over `face.Domain(0/1)` samples the *untrimmed* surface; for points on a
  trimmed face check `face.IsPointOnFace(u, v) == rg.PointFaceRelation.Interior`, or use
  `rg.Mesh.CreateFromBrep(brep, rg.MeshingParameters.FastRenderMesh)` vertices.

## 4. Point clouds

Read `.laz`/`.las` in host Python; numerics there (`numpy`, `scipy`, `open3d`, `scikit-learn`, `shapely`,
`opencv`).

```python
import laspy, numpy as np, open3d as o3d
l = laspy.read("input/cloud.laz")
P = np.c_[l.x, l.y, l.z]                                   # metres, input frame (keep it)
C = np.c_[l.red, l.green, l.blue]; C = C >> 8 if C.max() > 255 else C     # LAS colours are often 16-bit
o = P.mean(0)       # open3d works in float32: subtract a local origin (georeferenced x = 690000 -> 6 cm steps)
pcd = o3d.geometry.PointCloud(o3d.utility.Vector3dVector(P - o)).voxel_down_sample(0.02)
plane, inl = pcd.segment_plane(0.02, 3, 1000)              # largest plane (n, d) and its inliers
```

- **Levels:** peaks of the Z histogram (5 cm bins) are floors and ceilings; refine with the median Z of the
  points near each peak.
- **Directions:** histogram of the horizontal normal directions (`pcd.estimate_normals()`), or PCA of a
  wall band; rotate into that frame for slices and profiles.
- **Noise:** spread (std, or 1.4826 × MAD) of the distances of a plane's inliers to the plane, on a few large
  flat surfaces. It bounds the tolerance you can hold.
- **Slices as images:** bin a height band of points into a 2D grid (1–3 cm cells; count, mean colour or mean
  intensity per cell), write it with `cv2.imwrite`, then `Read` the PNG. Flip rows so north is up, and draw a
  scale (or note the cell size) so you can measure in the picture.
- **Planes and clusters:** repeated `segment_plane` with the inliers removed, or DBSCAN (`sklearn`) on points and
  normals; keep the points of each surface, not just its equation.

### Cloud in Rhino

To look at the model and the scan together, write a subsample (a few hundred thousand points are plenty) and load
it in an exec cell as a coloured `rg.PointCloud` on its own layer. Point clouds are not submitted, and sections
clip them like the model:

```python
# host Python
k = np.random.default_rng(0).choice(len(P), min(len(P), 200000), replace=False)
np.savetxt("work/cloud_view.txt", np.c_[P[k], C[k]], fmt="%.4f %.4f %.4f %d %d %d")
```
```bash
python tools/rh.py exec - <<'EOF'
pc = rg.PointCloud()
for line in open("work/cloud_view.txt"):
    x, y, z, r, g, b = line.split()
    pc.Add(rg.Point3d(float(x), float(y), float(z)), System.Drawing.Color.FromArgb(int(r), int(g), int(b)))
rhx.add(pc, part="scan", layer="scan")
EOF
python tools/rh.py run models/<name>.py --context --views "sec:z=1.5,sec:x=8,iso_sw"
```
Load a thin band (e.g. 5 cm around a plan-cut height) as its own layer to compare outlines in a plan section,
or colour the points by their distance to the model (§6) to see deviations in 3D. `clear --spec layer:scan`
removes it.

## 5. Validator — `v.*` in `validate(p, m, v)`

The validator checks the model's own consistency (solids, contacts, clashes, counts, classes); it does not see
the scan. Agreement with the scan is §6.

Part refs: part name, glob (`"col*"`), one item (`"walls[2]"`), a geometry object, or a list of those.
Every check takes `name="what this proves"` (use it), records PASS/FAIL with a detail and its run
time, and returns a bool. Default contact tolerance = 10 × doc tolerance; `tol=` overrides.

| check | passes when |
|---|---|
| `v.solid(part)` | every item is a closed, outward-oriented solid (closed meshes count) |
| `v.touching(a, b, tol=None, each=True, every_b=False, min_area=None)` | every item of `a` touches/crosses some item of `b`; `every_b=True`: touches **every** item of `b` (the detail lists who was reached); `min_area=`: with coincident **planar** face contact ≥ that area, summed over all contact faces (face vs edge/point contact; curved contact counts 0); `each=False`: at least one pair |
| `v.no_clash(a, b=None, min_volume=None)` | no shared volume between `a` and `b` (or within `a`) — even shallow (≥ ~0.02 mm) overlaps of large parts. Touching is fine. Closed solids/meshes: overlap volume. Open surface, open mesh or curve vs solid: fails if it passes **through** the solid. Pairs rhx cannot judge (huge meshes) count as a clash. Open vs open: crossings are a warning, not a failure |
| `v.connected(part=None)` | all items form one touching cluster — catches floating parts |
| `v.on_ground(part=None, z=0)` | lowest point is at `z` (for scans: the measured floor level, not 0) |
| `v.bbox(part, size=[x,y,z], min=[..], max=[..], tol=)` | bbox matches (`None` skips an axis) |
| `v.count(part, n=None, min=None, max=None)` | number of items |
| `v.semantic(part=None, classes=None)` | every item has a `semantic=` class in `classes` (default: the `model(classes=...)` vocabulary; runs automatically when one is declared) |
| `v.volume(part, expected, rel=0.01)` | total solid volume |
| `v.approx(name, actual, expected, tol=None, rel=None)` / `v.between(name, x, lo, hi)` | numeric facts |
| `v.check(name, bool, detail)` | anything else — e.g. a deviation statistic you computed in host Python and wrote to a JSON file the script reads |

`part=` may also be written `ref=`. Helpers: `v.distance(a, b)` (min gap, 0 = touching/crossing/
nested), `v.contact_area(a, b)`, `v.bbox_of(ref)` (`rg.BoundingBox`), `v.geoms(ref)` (geometry list),
`v.items(ref)` (**`[(label, geometry)]` tuples**). Automatic on every model: geometry produced, all
geometry valid, no inside-out solids (and a failing `validate() completed` if validate raised part-way);
warnings for open breps, degenerate objects, coordinates > 1e7 (unit mistake), duplicates.
Speed: checks between curved parts (pipes, helices) cost ~0.2 s per touching pair; the report shows
`[Ns]` for slow checks. Keep `b` narrow (the specific supports, not the whole model).

## 6. Checking the model against the scan

`python tools/rh.py export work/export` writes the model exactly as it would be submitted (same exporter, same
classes, metres, input frame). Load it next to the cloud in host Python:

```python
import json, laspy, numpy as np, open3d as o3d

def load_export(d):
    """rh.py export folder -> V (n,3) metres, {component id: F (m,3) indices into V}, {id: manifest entry}"""
    V, F, cur = [], {}, None
    for line in open(d + "/geometry.obj"):
        if line[:2] == "v ": V.append(line.split()[1:4])
        elif line[:2] == "o ": cur = line.split()[1]; F[cur] = []
        elif line[:2] == "f ": F[cur].append([int(t.split("/")[0]) - 1 for t in line.split()[1:4]])
    man = {c["id"]: c for c in json.load(open(d + "/submission.json"))["components"]}
    return np.array(V, float), {k: np.array(v) for k, v in F.items()}, man

l = laspy.read("input/cloud.laz"); P = np.c_[l.x, l.y, l.z]
V, F, man = load_export("work/export")
o = P.mean(0)                                             # float32 inside open3d: local origin
scene, gid2c = o3d.t.geometry.RaycastingScene(), {}
for c, f in F.items():
    u, inv = np.unique(f, return_inverse=True)
    gid2c[scene.add_triangles(o3d.core.Tensor((V[u] - o).astype(np.float32)),
                              o3d.core.Tensor(inv.reshape(-1, 3).astype(np.uint32)))] = c
ans = scene.compute_closest_points(o3d.core.Tensor((P - o).astype(np.float32)))
d = np.linalg.norm(P - o - ans["points"].numpy(), axis=1)    # scan -> model distance of every point
near = ans["geometry_ids"].numpy()                           # its nearest component (gid2c[...] -> id)
```
A few seconds for a million points. From `d` and `near`:

- **Deviation per component:** median and 95th percentile of `d` over the points whose nearest component it is
  (and `d` below a cut-off, so that unrelated points do not count). A median offset of a few cm on a wall means
  its face is in the wrong place; a large spread means a wrong shape, tilt or extent.
- **Where:** images of a height band or of one wall's points coloured by `d` (matplotlib `scatter`, clipped at a
  few cm), and `Read` them. Whole-plan images are dominated by floor and ceiling points: use bands.
- **Unexplained points:** `P[d > tol]`, voxel-downsampled and clustered (`sklearn.cluster.DBSCAN`, eps ≈ 0.1–0.2
  m); list each cluster's centre, size and height range, then look at it (slice image, or `shot --zoom` with the
  cloud loaded). A cluster is a component not modelled yet (find its class in `input/classes.json`), a scanning
  artefact, or a misfit of a modelled component.
- **Support:** sample points on each component's triangles (area-weighted) and measure their distance to the
  cloud (`scipy.spatial.cKDTree(P).query(S, distance_upper_bound=tol)`). Faces the scanner could not see (wall
  backs, slab undersides, faces against other components) have no points: judge support per face orientation
  (group the samples by triangle normal), not per component total.
- **Tolerance:** compare with the noise you measured (§4); points of a well-placed planar component sit within
  ~2–3 noise standard deviations of it.

Keep these scripts in `work/` and re-run them after each model change. Numbers do not replace looking: check
the places they point at in sections with the cloud (§4, §7).

## 7. Visual inspection protocol

The sheet: header (model, bbox and object count **without** labels, ERROR / FAILED / ALL CHECKS
PASS badge), numbered panels (view + display mode, camera position or screen axes, scale bar on
axis-aligned orthographic views only), legend (layer colour → part, count; bold = focus). Per-view
PNGs are full size (1000 px wide). `run` shows the model alone; `--context` adds the rest (the cloud).
The report's `metrics` table is the authoritative part list.

Look for, and note what you found:
- **Fit to the scan**: with the cloud loaded, plan sections (`sec:z=`) at several heights and vertical
  sections (`sec:x=`, `sec:y=`, or `dir:` views along a wall) — model outlines should run along the points;
  openings where the points have gaps; nothing modelled where there are no points.
- **Proportions & size**: silhouette vs the scan; header bbox vs the scan's extent; scale bars (only on
  top/front/right/... and plain sections — axonometric views are not to scale).
- **Joints**: gaps or floating parts (front/right/section views show contact lines best). Close-up:
  `shot --focus part:walls[2] --zoom x,y,z,r` (frames a cube of half-size r around a point; works with every
  view spec incl. sections and modes). Perspective close-ups also show whatever stands between camera and
  joint or behind it — add `--isolate`, or use front/right/`sec:` views.
- **Interpenetration / hidden internals**: `:ghosted` or `:xray` views and sections.
- **Alignment**: top view against the scale bar; walls parallel where the scan's walls are.
- **Completeness**: legend/report counts vs what the scan shows; nothing missing or doubled.
- **Surface problems**: black/dark or see-through faces in Shaded = open brep or flipped normals.
  In section views, cut faces are filled (darker part colour, black outline) — that is expected.
  Faces that exactly coincide with another part (trim-to-touch contacts) can show through it as dark
  patches; confirm with `v.no_clash` or a section before calling it a defect.
- **Symmetric models**: `iso_sw` and `iso_ne` look identical for 180°-symmetric objects — replace one
  with `iso_se`, `low_sw` or `under` in `VIEWS`.
- **Enclosed space** (rooms, corridors): `sec:z=<height>` plan cut, `sec:x=` / `sec:y=` cuts,
  `sec:...@iso_sw` to see a cut in 3D. A cut that misses the model is labelled `NO CUT` (+ warning).
If a picture can't settle a question, measure it (§6, `exec`, `v.distance`) or shoot a closer view —
never assume.

### View specs (`--views a,b,c` or `VIEWS = [...]` in the script)

- Perspective: `iso_sw` (default), `iso_se`, `iso_ne`, `iso_nw`, `low_sw`, `low_ne` (near eye
  level), `under` (from below). Parallel axonometric (not to scale): `axo_sw`, `axo_ne`.
- Orthographic (with scale bar): `top`, `bottom`, `front` (looks +Y), `back`, `left` (looks +X), `right` (looks −X).
- Display mode suffix: `:ghosted`, `:xray`, `:wire`, `:arctic`, `:technical`, `:pen`,
  `:rendered` (default `Shaded`), e.g. `iso_ne:xray`.
- Sections (coordinates in model units): `sec:z=1.5` (keep below, look down), `sec:-z=0.9` (keep above, look
  up), `sec:x=3` (keep x>3, look +X), `sec:-x=3` (keep x<3, look −X), likewise `y`;
  `@<preset>` for a 3D view of the cut (the camera is moved to the cut side automatically, label
  says `cam flipped`), `:mode` for a display mode. Framing is tight on what remains after the cut.
- Custom direction: `dir:1,-2,-0.5` (camera looks along this vector; commas inside are fine) — e.g. straight at
  a wall that does not run along X or Y.
- Default set: `iso_sw, iso_ne, top, front, right, iso_sw:ghosted`. A bad token is skipped with a warning.

## 8. Exec cells (CodeAct REPL)

`python tools/rh.py exec "CODE"` runs a cell in a **persistent namespace** (variables survive
between cells; `--reset` clears it). Preloaded: `Rhino`, `rg`, `sc`, `rs`, `System`, `rhx`, `math`,
`doc`. A trailing expression is echoed as `Out`. Each cell is one undo step. Multi-line cells:

```bash
python tools/rh.py exec - <<'EOF'
walls = rhx.find("part:walls")
[(o.Attributes.Name, round(o.Geometry.GetBoundingBox(True).Min.Z, 3)) for o in walls]
EOF
```
Useful: `rhx.find(spec)` (RhinoObjects; `o.Geometry`, `o.Attributes.Name` = `part[i]`),
`rhx.distance("part:door", "part:walls")` and `rhx.contact_area("part:walls[0]", "part:slab")`
(both take specs, RhinoObjects or geometry),
`v = rhx.Validator()` then `v.touching("part:a", "part:b")` (in cells, strings are object specs),
`rhx.add(geo, part="probe")` for experiments (`clear --script cells`), `--shot` to capture after.
Final geometry belongs in a model script — it must be reproducible from the script alone.

## 9. Files

```
input/                        the task's data (read only)
templates/model_template.py   copy for every new model
models/                       model scripts (+ models/lib/ for shared helpers) and the generic examples
work/                         your analysis scripts, images, exports (any layout you like)
output/REPORT.md              the report the task asks for
tools/rh.py                   host CLI (the only entry point you call)
tools/rhino_side/rhx/         runs inside Rhino: core (model/add/layers/find), checks, views, metrics, export, runner
runs/<stamp>_<name>/          per run: result.json, sheet.png, shots/*.png, script_snapshot.py, model.3dm (--save)
.rhx/                         bridge state: jobs/ (exec/info/... scratch), locks
```

## 10. Failure modes and recovery

| symptom | do this |
|---|---|
| `Rhino is not running` | `rh.py start` |
| `your Rhino instance (pid N) is gone` / `Rhino exited while running the job` | it crashed/closed: `rh.py start --new`, then pass its PID with `--rhino` on every command |
| `job ... CANCELLED (it will not run)` | Rhino was busy: `rh.py window` and **Read** the PNG (dialog? command waiting?) → `rh.py esc`; then retry — the job did not run |
| `job STARTED but no result after Ns` | long computation or infinite loop (Rhino UI frozen): wait / raise `--timeout`; `window`; `esc`. The late result is printed by the next command |
| `USAGE ERROR` (exit 4) | your command line or file (missing path, bad JSON, non-UTF-8 cell file) — fix the call |
| `still busy with job X` | the previous job is unfinished: wait; `--force` only if it is truly gone |
| `cmd` reports *FAILED/cancelled* | the macro left a prompt unanswered (auto-Escape after 20 s) — read the `rhino command line` section |
| every script fails with *Script server execute error … Compile Error* | Rhino's Python engine is wedged: `rh.py start --new` and continue with the new PID |
| `export` lists components with class none | their class is missing or not in `input/classes.json` — fix the `semantic=` / user text |
| `INTERNAL ERROR (bug in tools/rh.py)` | bridge bug, not your model: work around it and note it |

Never block Rhino on user input: no `rs.Get*`, `rs.MessageBox`, `Rhino.Input.*`, `input()`, no
dialog commands. `cmd` macros use dash-forms (`-_Command`) and must answer **every** prompt —
prefer RhinoCommon in a script over macros. Loading very large point clouds (millions of points) into Rhino
slows every later job: subsample.

## 11. Variants

Each `run --set ...` gets its own `runs/` dir and sheet, so a parameter sweep is a shell loop:
```bash
for t in 0.15 0.20 0.25; do python tools/rh.py run models/building.py --set wall_t=$t --name wall_t$t; done
```
The doc holds only the last variant (re-runs replace the script's objects); `--save` keeps each.
