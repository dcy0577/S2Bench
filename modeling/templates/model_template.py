#! python3
"""
MODEL       <short-name>                        (file: models/<short-name>.py)
INTENT      <what is being modelled and why; the 2-3 facts a reviewer must know>
FRAME       units m | input frame of the scan, no offset | +Z up | local frame: <origin, axis along ...>
DATA        <where the parameters come from: which points, which fit; work/ scripts and files they used>
ACCEPTANCE  (lines checked inside Rhino are mirrored by a check in validate(); agreement with the scan is
             measured on the export, see the manual)
  - <e.g. every component a closed solid with a class from input/classes.json>
  - <e.g. walls stand on the slab and meet the ceiling; doors sit in their openings without clashing>
  - <e.g. scan -> model deviation per wall within <tol> (median), unexplained clusters accounted for>
RUN         python tools/rh.py run models/<short-name>.py [--set key=value ...]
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
# Units the PARAMS are written in. rhx refuses to run if the document is in other units AND holds
# the user's objects (it would silently rescale their work) -- then ask the user what to do.
UNITS = "m"

# Every dimension lives here, named, with units and where it was measured. Overridable: --set width=1.5
PARAMS = dict(
    x0=0.0,          # m, west face of the block: median x of its points (work/measure.py)
    y0=0.0,          # m, south face
    z0=0.0,          # m, floor level: Z-histogram peak, median of points within 2 cm
    width=1.2,       # m, X extent
    depth=0.6,       # m, Y extent
    height=0.75,     # m, Z extent
)

# Views for this model's contact sheet (CLI --views overrides). Add sections for interiors.
VIEWS = ["iso_sw", "iso_ne", "top", "front", "right", "iso_sw:ghosted"]

# The task's class specification (None outside Scan-to-BIM tasks); then m.add(part, geo, semantic="<class>").
CLASSES = "input/classes.json"


# ---------------------------------------------------------------- geometry
def build(p, m):
    """Pure geometry from parameters: RhinoCommon (rg.*) only -- no scriptcontext/doc access,
    no rhinoscriptsyntax, no RunScript. That keeps it portable to a Grasshopper / Hops /
    Rhino.Compute component later. Put every piece into the doc with m.add(part, geometry)."""
    x0, y0, z0 = p["x0"], p["y0"], p["z0"]
    W, D, H = p["width"], p["depth"], p["height"]
    body = rg.Box(rg.Plane.WorldXY, rg.Interval(x0, x0 + W), rg.Interval(y0, y0 + D), rg.Interval(z0, z0 + H))
    m.add("body", body.ToBrep(), color=(31, 119, 180), semantic="<class from input/classes.json>")


# ---------------------------------------------------------------- acceptance
def validate(p, m, v):
    """Executable acceptance criteria -- one check per ACCEPTANCE line above that Rhino can decide."""
    v.solid("body")
    v.bbox("body", size=[p["width"], p["depth"], p["height"]], tol=0.001)
    v.on_ground(z=p["z0"])
    # Every check takes name="what this proves" -- use it, the report is read by people too.
    # v.touching("walls", "slab", name="walls stand on the slab")
    # v.touching("walls", "slab", min_area=0.1, name="walls bear on the slab with full faces")
    # v.touching("ceiling", "walls", every_b=True, name="ceiling meets every wall")
    # v.no_clash("doors", "walls", name="doors sit in their openings, no clash")
    # v.connected(name="one connected structure")
    # v.count("doors", n=len(DOORS))
    # v.approx("storey height", v.bbox_of("walls").Max.Z - p["z0"], p["storey_h"], tol=0.01)
    # v.check("wall deviation <= tol", dev["walls"] <= p["tol"], "%.3f m" % dev["walls"])  # from a JSON in work/
    # m.metric("floor_area_m2", p["width"] * p["depth"])


if __name__ == "__main__":
    rhx.model(PARAMS, build, validate, views=VIEWS, units=UNITS, classes=CLASSES)
