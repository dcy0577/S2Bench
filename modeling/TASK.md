# Task

Reconstruct a high-fidelity, accurate model of the structure captured in the data in `input/`, in Rhino 8.

## Inputs

- `input/classes.json`: class specification
- `input/cloud.laz`: point cloud (LAZ; xyz, available rgb and intensity; metres, Z up)

## Requirements

- Model every component you can identify in the data as its own object; solid elements as closed solids.
- Terrain and vegetation may be modelled coarsely; all other components with high fidelity and accuracy.
- Use the coordinate frame of the input: metres, Z up, no offset, rotation or scaling.
- Give every component exactly one class from `input/classes.json`.
- Write a short report to `output/REPORT.md`: what you modelled and how, your assumptions, what you could not
  model.

## Acceptance

Before you stop, check the model against the scan the way a surveyor or BIM engineer checks an as-built model
before handing it over. The scan is the reference: a model that is valid but does not follow the points is not
finished. `AGENTS.md` shows how to get your model's geometry into Python next to the cloud.

1. **Tolerance.** Measure the scan's noise (for example the spread of points about planes fitted to large flat
   surfaces) and choose an acceptance tolerance from it and from the level of detail you can model.
2. **Deviation, scan to model.** For the points of every component, compute their distance to the model
   surface. Summarise per component (median, 95th percentile) and look at where the large deviations are, for
   example in colour-coded plan cuts and wall elevations. A component whose points are systematically off is
   misplaced, mis-sized or the wrong shape: correct it.
3. **Unexplained points.** Group the points that are farther than the tolerance from every component into
   clusters and account for each: a component you have not modelled yet (model it if a class in
   `input/classes.json` fits it), a scanning artefact (noise, reflections, mixed points at edges, points seen
   through openings), or an error in a modelled component (fix it).
4. **Support, model to scan.** Every component should be backed by points on the faces the scanner could see
   (the backs of walls, slab undersides and faces against other components cannot be seen). A component without
   such support is a guess: keep it only where the data implies it, for example a wall continuing behind an
   occluding object, and say so in the report. Do not add geometry just to cover points.
5. **Sections.** Cut model and cloud together at several heights and across the main directions: the model's
   outlines should run along the points.
6. **Components and classes.** Counts (doors, windows, columns, ...) match what the scan shows, dimensions are
   plausible (wall and slab thickness, door height), and every component has the right class.
7. **Report.** Add an acceptance section to `output/REPORT.md`: the noise and the tolerance you chose, deviation
   statistics (all points and per class), the unexplained clusters and what you decided about each, components
   you inferred without direct support, and what remains outside the tolerance and why.

These checks are the minimum. Add any further checks the structure or the data call for, as you judge best.

Correct what the checks reveal and check again; report what you could not correct.

## Rhino

- The toolkit is in this folder, its manual in `AGENTS.md`. Classes: pass
  `semantic="<class>"` to `m.add(...)` in a model script; objects added any other way need the object user
  text `scan2bim.class = <class>`.
- Your submission is the geometry in the Rhino document when you stop: leave only the final model there.
  Hidden objects, objects on hidden layers, curves, points, point clouds and text dots are not submitted.
  `python tools/rh.py export <folder>` writes the submission as it would be exported now.
  Keep the final model script(s) in `models/`.

## Rules

- Work only inside this folder and only with the files given here.
- `python` on the PATH is Python 3.10 with numpy, scipy, pandas, open3d, laspy (LAZ), trimesh, rtree,
  ifcopenshell, shapely, scikit-learn, scikit-image, opencv (cv2), networkx, matplotlib, pillow, tqdm, rhino3dm
  (.3dm files), manifold3d (trimesh booleans) and mapbox-earcut (polygon triangulation).
  No other packages can be installed, and there is no internet access.
- Nobody answers questions during the run: decide yourself and record your decisions in the report.
