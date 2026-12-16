"""Submission -> IFC4 (the Experiment 1 BIM deliverable for tools without a usable native IFC export).

One element per component, contained in one storey, with a tessellated body ("Tessellation") in metres and
coordinates unchanged (cloud frame, identity placements): an IfcPolygonalFaceSet whose faces are the component's
planar faces (coplanar triangles merged, holes kept; polyfaces.py) where that at least halves the face count, else an
IfcTriangulatedFaceSet. Both use exactly the submitted triangles' vertices and surface. Entity: the component's own
ifc_entity if it is a valid IFC4 element (*StandardCase / *ElementedCase -> their supertype), else the class mapping
of classes.json, else IfcBuildingElementProxy. Pset Scan2BIM carries Class and SourceId, so the evaluator reads the
class back with class_source "pset"; an unclassified component keeps a Class that is not in the vocabulary
(class_tag), so the reader's entity fallback cannot classify it. GlobalIds are uuid5 of the component id: re-exports
of the same submission give the same GlobalIds.

With a presentation (a Rhino submission's model.3dm, rhino_native.py) every body gets the component's Rhino display
colour (IfcSurfaceStyle; transparency from its render material), its layer (IfcPresentationLayerAssignment), its
render material (IfcMaterial) and Psets Rhino (ObjectId, Layer, Material) and Rhino_UserText (object user text).
Without one, the manifest's layer still becomes the presentation layer.
"""
import os
import uuid
from collections import Counter

import numpy as np

from .ifcio import SKIP
from .polyfaces import planar_faces
from .vocab import ifc_options, split_ifc

SCHEMA = "IFC4"
NAMESPACE = uuid.UUID("5b2f1c3e-8a4d-5e6f-9a0b-c1d2e3f4a5b6")     # fixed: never change (GlobalIds derive from it)
AUX_NAMESPACE = uuid.uuid5(NAMESPACE, "scan2bim-aux")               # project, storey, psets, relationships
PROXY = "IfcBuildingElementProxy"
MARK = "scan2bim_eval ifc_export"                                   # FILE_NAME originating system (overwrite guard)
DERIVED = ("entity", "ambiguous")                                  # class sources not written as a tag
UNCLASSIFIED = "(unclassified)"            # Class of an untagged mesh-package component (never a vocabulary name)
DEPRECATED = ("StandardCase", "ElementedCase")   # IFC4 subtypes outside the Reference View: written as supertype
POLY_MAX_RATIO = 0.5     # a polygon face entity costs about three triangles of an IfcTriangulatedFaceSet


def _guid(ns, key):
    import ifcopenshell.guid
    return ifcopenshell.guid.compress(uuid.uuid5(ns, str(key)).hex)


def element_guid(cid):
    """GlobalId of the element written for component id `cid` (uuid5 over NAMESPACE, IFC-compressed)."""
    return _guid(NAMESPACE, cid)


def _is_guid(s):
    import ifcopenshell.guid
    try:
        return isinstance(s, str) and len(s) == 22 and s[0] in "0123" and ifcopenshell.guid.compress(
            ifcopenshell.guid.expand(s)) == s
    except Exception:  # noqa: BLE001
        return False


def _decl(name):
    """IFC4 entity declaration for an instantiable IfcElement subtype the evaluator reads back, else None.
    *StandardCase / *ElementedCase give their supertype: they are not in the Reference View, and their WHERE rules
    need material set usages / parts that a tessellated body does not have (IfcWallStandardCase -> IfcWall)."""
    import ifcopenshell.ifcopenshell_wrapper as W
    if not name:
        return None
    try:
        d = W.schema_by_name(SCHEMA).declaration_by_name(str(name).strip())
    except Exception:  # noqa: BLE001 -- unknown entity name
        return None
    if not isinstance(d, W.entity):
        return None
    while d.name().endswith(DEPRECATED):
        d = d.supertype()
    if d.is_abstract():
        return None
    chain, s = set(), d
    while s is not None:
        chain.add(s.name())
        s = s.supertype()
    return d if "IfcElement" in chain and not chain.intersection(SKIP) else None


def choose_entity(c, vocab):
    """(IFC4 entity name, requested predefined type or None, source: component | class | default)."""
    cands = [(split_ifc(c.ifc_entity), "component")]
    if c.cls and vocab is not None and c.cls in vocab:
        cands += [(opt, "class") for opt in ifc_options(vocab.ifc.get(c.cls))]   # 'IfcDoor|IfcWindow': in order
    for (ent, pre), src in cands:
        d = _decl(ent)
        if d is not None:
            return d.name(), pre, src
    return PROXY, None, "default"


def class_tag(c, form):
    """Scan2BIM.Class to write (None = no Class), chosen so that the evaluator's IFC reader with its default entity
    fallback gives the component the class it has in the submission: the class itself; the raw tag if it is not in
    the vocabulary (read back as 'invalid'); UNCLASSIFIED for an untagged mesh-package component (the OBJ reader has
    no entity fallback, the IFC reader would otherwise apply one); no Class when the class came from, or is left to,
    the entity fallback of an IFC submission (the reader re-derives it from the same entity)."""
    if c.cls is not None:
        return None if c.cls_source in DERIVED else c.cls
    if c.cls_source == "invalid" and str(c.cls_raw or "").strip():
        return str(c.cls_raw)
    return UNCLASSIFIED if form != "ifc" and c.cls_source not in DERIVED else None


def predefined(entity, pre):
    """(PredefinedType, ObjectType) for a requested predefined type: the enum value if the entity has it, else
    USERDEFINED + ObjectType, else (entity without PredefinedType) ObjectType only."""
    import ifcopenshell.util.attribute as ua
    if not pre or not str(pre).strip():
        return None, None
    p = str(pre).strip()
    d = _decl(entity)
    attr = next((a for a in d.all_attributes() if a.name() == "PredefinedType"), None) if d else None
    items = {x.upper(): x for x in (ua.get_enum_items(attr) if attr else ())}
    if p.upper() == "USERDEFINED":
        return None, None                         # USERDEFINED needs an ObjectType we do not have
    if p.upper() in items:
        return items[p.upper()], None
    if "USERDEFINED" in items:
        return "USERDEFINED", p
    return None, p


def _compact(V, F):
    used = np.unique(F)
    remap = np.full(len(V), -1, dtype=np.int64)
    remap[used] = np.arange(len(used))
    return V[used], remap[F]


def _mesh(V, F):
    """Finite, non-degenerate, welded (1e-6 m) triangles with only used vertices: (V, F 0-based, closed)."""
    from .mesh import clean, mesh_report, weld
    V, F, _ = clean(V, F)
    if len(F):
        V, F = weld(*_compact(V, F))     # compact first: unused non-finite vertices must not reach weld
    if not len(F):
        return np.zeros((0, 3)), np.zeros((0, 3), dtype=np.int64), False
    V, F = _compact(V, F)
    r = mesh_report(V, F)
    return V, F, bool(r["closed"] and r["oriented"] and r["volume_m3"] > 0)


def _same_surface(geom, fs, V, F, closed):
    """True if IfcOpenShell tessellates the face set back to the mesh's area (and closedness): it drops some valid
    polygon faces (e.g. a quad filling a hole of a coplanar face with the same loop)."""
    import ifcopenshell.geom
    from .mesh import mesh_report, tri_areas_normals
    try:
        sh = ifcopenshell.geom.create_shape(geom, fs)
    except Exception:  # noqa: BLE001
        return False
    v = np.asarray(sh.verts, dtype=np.float64).reshape(-1, 3)
    t = np.asarray(sh.faces, dtype=np.int64).reshape(-1, 3)
    want = float(tri_areas_normals(V, F)[0].sum())
    if not len(t) or abs(float(tri_areas_normals(v, t)[0].sum()) - want) > 1e-6 * want:
        return False
    return not closed or mesh_report(v, t)["closed"]


def _face_set(f, V, F, closed, faces, geom=None):
    """Body item of one component: IfcPolygonalFaceSet of its planar faces (faces="polygons", where merging at least
    halves the face count and, with geom settings, IfcOpenShell reads it back unchanged), else
    IfcTriangulatedFaceSet. Returns (item, polygon set rejected by the read-back check)."""
    poly = planar_faces(V, F, max_ratio=POLY_MAX_RATIO) if faces == "polygons" else None
    if poly:
        used = np.unique(np.concatenate([np.asarray(lp) for outer, holes in poly for lp in [outer] + holes]))
        remap = np.zeros(len(V), dtype=np.int64)
        remap[used] = np.arange(1, len(used) + 1)
        items = [f.create_entity("IfcIndexedPolygonalFaceWithVoids", CoordIndex=remap[outer].tolist(),
                                 InnerCoordIndices=[remap[h].tolist() for h in holes]) if holes else
                 f.create_entity("IfcIndexedPolygonalFace", CoordIndex=remap[outer].tolist())
                 for outer, holes in poly]
        fs = f.create_entity("IfcPolygonalFaceSet", Coordinates=f.create_entity(
            "IfcCartesianPointList3D", CoordList=V[used].tolist()), Closed=closed, Faces=items)
        if geom is None or _same_surface(geom, fs, V, F, closed):
            return fs, False
        for e in [fs, fs.Coordinates] + items:
            f.remove(e)
    return f.create_entity("IfcTriangulatedFaceSet", Coordinates=f.create_entity(
        "IfcCartesianPointList3D", CoordList=V.tolist()), Closed=closed, CoordIndex=(F + 1).tolist()), bool(poly)


def _surface_style(f, cache, pres):
    """Shared IfcSurfaceStyle for a display colour + render material (one per distinct look)."""
    key = (pres["color"], round(pres["transparency"], 4), pres["material"])
    if key not in cache:
        r, g, b = (x / 255.0 for x in pres["color"])
        shading = f.create_entity("IfcSurfaceStyleShading", SurfaceColour=f.create_entity(
            "IfcColourRgb", Red=r, Green=g, Blue=b), Transparency=key[1] or None)
        cache[key] = f.create_entity("IfcSurfaceStyle", Name=pres["material"] or "#%02x%02x%02x" % pres["color"],
                                     Side="BOTH", Styles=[shading])
    return cache[key]


def write_ifc(sub, vocab, out_path, schema=SCHEMA, presentation=None, faces="polygons"):
    """Write `sub` (submission.Submission) as an IFC4 file; return a summary dict (elements per entity, ...).
    presentation: {component id: entry of rhino_native.load_presentation} or None. faces: "polygons" (planar faces
    where they pay off) or "triangles" (every body an IfcTriangulatedFaceSet)."""
    import ifcopenshell
    import ifcopenshell.api.aggregate
    import ifcopenshell.api.context
    import ifcopenshell.api.geometry
    import ifcopenshell.api.pset
    import ifcopenshell.api.root
    import ifcopenshell.api.unit
    from . import __version__
    from .vocab import Vocabulary
    api = ifcopenshell.api
    if str(schema).upper() != SCHEMA:
        raise ValueError("only %s is supported, got %r" % (SCHEMA, schema))
    if isinstance(vocab, str):
        vocab = Vocabulary.load(vocab)
    aux = lambda key: _guid(AUX_NAMESPACE, key)  # noqa: E731
    f = ifcopenshell.file(schema=SCHEMA)
    f.header.file_description.description = ("ViewDefinition [ReferenceView_V1.2]",)
    f.header.file_name.name = os.path.basename(out_path)
    f.header.file_name.originating_system = "%s %s" % (MARK, __version__)
    f.header.file_name.preprocessor_version = "IfcOpenShell %s" % ifcopenshell.version

    project = api.root.create_entity(f, ifc_class="IfcProject", name="Scan2BIM submission")
    project.GlobalId = aux("project")
    project.Description = "converted by %s from %s (%s)" % (MARK, sub.form, sub.software or "unknown software")
    units = [api.unit.add_si_unit(f, unit_type=t) for t in ("LENGTHUNIT", "AREAUNIT", "VOLUMEUNIT",
                                                             "PLANEANGLEUNIT")]
    api.unit.assign_unit(f, units=units).Units = units          # metre, no prefix; fixed order
    model = api.context.add_context(f, context_type="Model")
    body = api.context.add_context(f, context_type="Model", context_identifier="Body", target_view="MODEL_VIEW",
                                   parent=model)
    parent, spatial = project, []
    for cls, name in (("IfcSite", "Site"), ("IfcBuilding", "Building"), ("IfcBuildingStorey", "Storey 0")):
        s = api.root.create_entity(f, ifc_class=cls, name=name)
        s.GlobalId = aux(cls)
        rel = api.aggregate.assign_object(f, products=[s], relating_object=parent)
        rel.GlobalId = aux("aggregates:" + cls)
        spatial.append(s)
        parent = s
    # placements only after the aggregate API calls: they re-create (and delete) existing placements
    origin = f.createIfcAxis2Placement3D(f.createIfcCartesianPoint((0.0, 0.0, 0.0)), None, None)
    rel_to = None
    for s in spatial:
        s.ObjectPlacement = rel_to = f.createIfcLocalPlacement(rel_to, origin)
    storey = spatial[-1]
    storey.Elevation = 0.0

    reuse = sub.form == "ifc"            # IFC input: keep its GlobalIds
    presentation = presentation or {}
    geom = None
    if faces == "polygons":
        import ifcopenshell.geom
        geom = ifcopenshell.geom.settings()
        geom.set("use-world-coords", True)
    used, elements, warns = set(), [], []
    ents, srcs, tags, swaps, n_empty = Counter(), Counter(), Counter(), Counter(), 0
    bodies, styles, layers, materials, looks = Counter(), {}, {}, {}, Counter()
    for c in sub.components:
        pres = presentation.get(c.id)
        ent, pre, src = choose_entity(c, vocab)
        if c.ifc_entity and src != "component":
            warns.append("component %s: ifc_entity %r is not an IFC4 element -> %s" % (c.id, c.ifc_entity, ent))
        elif src == "component" and str(split_ifc(c.ifc_entity)[0]).strip().lower() != ent.lower():
            swaps[(split_ifc(c.ifc_entity)[0].strip(), ent)] += 1
        gid = c.id if reuse and _is_guid(c.id) else element_guid(c.id)
        k = 0
        while gid in used:               # cannot happen for unique ids; keeps GlobalIds unique regardless
            k += 1
            gid = element_guid("%s#%d" % (c.id, k))
        used.add(gid)
        el = api.root.create_entity(f, ifc_class=ent, name=c.name)
        el.GlobalId = gid
        pt, ot = predefined(ent, pre)
        if pt is not None:
            el.PredefinedType = pt
        if ot is not None:
            el.ObjectType = ot
        el.ObjectPlacement = f.createIfcLocalPlacement(storey.ObjectPlacement, origin)
        V, F, closed = _mesh(c.V, c.F)
        layer = (pres or {}).get("layer") or (c.meta or {}).get("layer")
        if len(F):
            fs, rejected = _face_set(f, V, F, closed, faces, geom)
            bodies[fs.is_a()] += 1
            looks["polygons_rejected"] += rejected
            rep = f.create_entity("IfcShapeRepresentation", ContextOfItems=body, RepresentationIdentifier="Body",
                                  RepresentationType="Tessellation", Items=[fs])
            api.geometry.assign_representation(f, product=el, representation=rep)
            if pres:
                f.create_entity("IfcStyledItem", Item=fs, Styles=[_surface_style(f, styles, pres)])
                looks["styled"] += 1
            if layer:
                layers.setdefault(str(layer), []).append(rep)
        else:
            n_empty += 1
            warns.append("component %s: no valid triangles -> element without geometry" % c.id)
        ps = api.pset.add_pset(f, product=el, name="Scan2BIM")
        ps.GlobalId = aux("pset:" + gid)
        ps.DefinesOccurrence[0].GlobalId = aux("pset-rel:" + gid)
        tag = class_tag(c, sub.form)
        props = {"Class": tag, "SourceId": f.create_entity("IfcIdentifier", str(c.id))}
        api.pset.edit_pset(f, pset=ps, properties=props)
        if pres:
            props = {"ObjectId": f.create_entity("IfcIdentifier", pres["object_id"])}
            for k in ("layer", "material"):
                if pres.get(k):
                    props[k.capitalize()] = f.create_entity("IfcLabel", str(pres[k]))
            text = {k: f.create_entity("IfcText", v) for k, v in sorted(pres["user_text"].items()) if k.strip()}
            for name, key, values in (("Rhino", "rhino", props), ("Rhino_UserText", "usertext", text)):
                if values:
                    ps = api.pset.add_pset(f, product=el, name=name)
                    ps.GlobalId = aux("pset-%s:%s" % (key, gid))
                    ps.DefinesOccurrence[0].GlobalId = aux("pset-%s-rel:%s" % (key, gid))
                    api.pset.edit_pset(f, pset=ps, properties=values)
            looks["user_text"] += bool(text)
            if pres.get("material"):
                materials.setdefault(pres["material"], []).append(el)
        elements.append(el)
        ents[ent] += 1
        srcs[src] += 1
        tags["fallback" if tag is None else "unclassified" if tag == UNCLASSIFIED else "class" if c.cls else
             "invalid"] += 1
    for (a, b), n in sorted(swaps.items()):
        warns.append("%d component(s): ifc_entity %s written as %s (not in the IFC4 Reference View)" % (n, a, b))
    if elements:
        f.create_entity("IfcRelContainedInSpatialStructure", GlobalId=aux("contains"), Name="Storey 0 elements",
                        RelatedElements=elements, RelatingStructure=storey)
    for name, reps in layers.items():
        f.create_entity("IfcPresentationLayerAssignment", Name=name[:255], AssignedItems=reps)
    for name, els in materials.items():
        f.create_entity("IfcRelAssociatesMaterial", GlobalId=aux("material:" + name), RelatedObjects=els,
                        RelatingMaterial=f.create_entity("IfcMaterial", Name=name[:255]))
    d = os.path.dirname(os.path.abspath(out_path))
    os.makedirs(d, exist_ok=True)
    f.write(out_path)
    return {"path": os.path.abspath(out_path), "schema": SCHEMA, "elements": len(elements),
            "entities": dict(sorted(ents.items())), "entity_sources": dict(sorted(srcs.items())),
            "class_tags": dict(sorted(tags.items())), "without_geometry": n_empty,
            "bodies": dict(sorted(bodies.items())), "polygon_sets_rejected": looks["polygons_rejected"],
            "presentation": {"styled": looks["styled"], "styles": len(styles), "layers": len(layers),
                             "materials": len(materials), "with_user_text": looks["user_text"]},
            "warnings": warns}


def _ours(path):
    """True if an existing file's HEADER says it was written by this module (safe to overwrite)."""
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            head = fh.read(4096)
    except OSError:
        return False
    return MARK in head.split("ENDSEC;", 1)[0]


def _same(a, b):
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _other_ifc(out):
    """The .ifc file that writing `out` would join in a folder without submission.json, else None. Such a folder
    is a submission only while it holds exactly one .ifc (load_submission), so a second one makes it unreadable."""
    d = os.path.dirname(out)
    if not os.path.isdir(d) or os.path.isfile(os.path.join(d, "submission.json")):
        return None
    others = [x for x in os.listdir(d) if x.lower().endswith(".ifc") and not _same(os.path.join(d, x), out)]
    return others[0] if len(others) == 1 else None


def cmd_to_ifc(a):
    from .submission import SubmissionError, load_submission
    from .vocab import Vocabulary
    vocab = Vocabulary.load(a.classes)
    try:
        sub = load_submission(a.submission, vocab, class_fallback="none")   # write explicit tags only
    except SubmissionError as e:
        print("INVALID SUBMISSION: %s" % e)
        return 1
    src = os.path.abspath(a.submission)
    geom = src if os.path.isfile(src) else os.path.join(src, sub.info.get("geometry") or sub.info.get("file") or "")
    out = os.path.join(src, "model.ifc") if os.path.isdir(src) else geom
    out = os.path.abspath(a.out or (os.path.splitext(geom)[0] + ".ifc4.ifc" if _same(out, geom) else out))
    if _same(out, geom):
        print("REFUSED: %s is the submission's own geometry; pass --out" % out)
        return 1
    other = _other_ifc(out)
    if other:
        print("REFUSED: %s has no submission.json and holds %s; a second .ifc would make it an unreadable "
              "submission folder; pass --out outside that folder" % (os.path.dirname(out), other))
        return 1
    if os.path.exists(out) and not a.force and not _ours(out):
        print("REFUSED: %s exists and was not written by to-ifc (native deliverable?); pass --out or --force" % out)
        return 1
    native = None if a.no_native else a.native or (
        os.path.join(src, "model.3dm") if os.path.isfile(os.path.join(src, "model.3dm")) else None)
    pres, pwarn = None, []
    if native:
        try:
            from .rhino_native import load_presentation
            pres, pwarn = load_presentation(native, sub.components)
        except Exception as e:  # noqa: BLE001 -- the deliverable is still written, only without Rhino's presentation
            pwarn = ["presentation not read from %s: %s: %s" % (native, type(e).__name__, e)]
    s = write_ifc(sub, vocab, out, schema=a.schema, presentation=pres, faces="triangles" if a.triangles else
                  "polygons")
    for k in ("path", "schema", "elements", "entities", "entity_sources", "class_tags", "without_geometry",
              "bodies", "polygon_sets_rejected"):
        print("%-18s %s" % (k, s[k]))
    print("%-18s %s" % ("presentation", "%s: %s" % (native, s["presentation"]) if pres is not None else
                        "none (layers from the manifest)"))
    for w in sub.warnings[:50] + pwarn + s["warnings"][:50]:
        print("WARNING %s" % w)
    print("OK" if s["elements"] else "EMPTY: no components written")
    return 0 if s["elements"] else 1


def add_parser(subparsers):
    """Register the `to-ifc` subcommand on an argparse subparsers object."""
    c = subparsers.add_parser("to-ifc", help="convert a submission (mesh package) to an IFC4 deliverable")
    c.add_argument("submission", help="submission folder (or .ifc file)")
    c.add_argument("--classes", required=True, help="input/classes.json of the scene")
    c.add_argument("--out", help="output .ifc (default <submission>/model.ifc, or <ifc stem>.ifc4.ifc for IFC "
                                 "geometry; never a second .ifc in a folder without submission.json)")
    c.add_argument("--schema", default=SCHEMA, choices=[SCHEMA])
    c.add_argument("--force", action="store_true", help="overwrite an existing .ifc not written by to-ifc")
    c.add_argument("--native", help="Rhino .3dm with the components' objects (colours, layers, materials, user "
                                    "text; default <submission>/model.3dm if present)")
    c.add_argument("--no-native", action="store_true", help="ignore model.3dm: no colours, materials, user text")
    c.add_argument("--triangles", action="store_true",
                   help="IfcTriangulatedFaceSet bodies only (default: planar polygon faces where they pay off)")
    c.set_defaults(func=cmd_to_ifc)
    return c
