"""IFC -> per-element triangle meshes in metres (world coordinates), with the attributes the evaluator needs."""
import multiprocessing
import os

import numpy as np

from .vocab import norm

SKIP = ("IfcFeatureElement", "IfcVirtualElement")   # openings/projections are part of the host geometry
PSET_NAMES = ("scan2bim", "pset scan2bim")         # Scan2BIM property set names, compared with vocab.norm


def _rep_types(el):
    out = []
    rep = getattr(el, "Representation", None)
    for r in (rep.Representations if rep else []) or []:
        if (r.RepresentationIdentifier or "") not in ("Body", "Facetation", ""):
            continue
        t = r.RepresentationType or ""
        if t == "MappedRepresentation":
            for it in r.Items or []:
                try:
                    t = it.MappingSource.MappedRepresentation.RepresentationType or t
                except AttributeError:
                    pass
        out.append(t)
    return sorted(set(out))


def _class_refs(el):
    import ifcopenshell.util.classification as uc
    out = []
    try:
        refs = uc.get_references(el)
    except Exception:  # noqa: BLE001
        return out
    for r in refs:
        for attr in ("Identification", "ItemReference", "Name"):
            v = getattr(r, attr, None) if hasattr(r, attr) else None
            if v:
                out.append(str(v))
    return out


def load_ifc(path, threads=None, deflection=0.001):
    """Return (elements, info). elements: list of dicts with guid, step_id, entity, predefined, object_type, name,
    parent (GlobalId of an aggregating element or None), psets, class_refs, rep_types, V (n,3) float64 [m],
    F (m,3) int64. Elements without body geometry are included with empty V/F (so aggregates can be resolved)."""
    import ifcopenshell
    import ifcopenshell.geom
    import ifcopenshell.util.element as ue
    import ifcopenshell.util.unit as uu

    f = ifcopenshell.open(path)
    info = {"schema": f.schema, "file": os.path.basename(path), "warnings": []}
    try:
        info["length_unit_to_m"] = float(uu.calculate_unit_scale(f))
    except Exception:  # noqa: BLE001
        info["length_unit_to_m"] = None
    els = [e for e in f.by_type("IfcElement") if not any(e.is_a(t) for t in SKIP)]
    # other products with a body (openings, voiding features, IfcBridgePart ...) only when explicitly tagged with a
    # Scan2BIM class: some class specifications map scored classes to them (Rohbau3D cutouts, STSD bolt holes).
    # Found through the Scan2BIM property sets themselves (fast on large files).
    have = {e.id() for e in els}
    for ps in f.by_type("IfcPropertySet"):
        if norm(ps.Name or "") not in PSET_NAMES:
            continue
        if not any(norm(getattr(p, "Name", "")) == "class" and getattr(p, "NominalValue", None) is not None
                   for p in ps.HasProperties or []):
            continue
        rels = list(getattr(ps, "DefinesOccurrence", None) or getattr(ps, "PropertyDefinitionOf", None) or [])
        for rel in rels:
            for e in rel.RelatedObjects or []:
                if (e.is_a("IfcProduct") and e.id() not in have and getattr(e, "Representation", None) is not None
                        and not (e.is_a("IfcSpatialStructureElement") and not e.is_a("IfcFacilityPart"))):
                    els.append(e)
                    have.add(e.id())
    out = {}
    for e in els:
        parent = ue.get_aggregate(e)
        try:
            psets = ue.get_psets(e)
        except Exception:  # noqa: BLE001
            psets = {}
        out[e.id()] = dict(
            guid=e.GlobalId, step_id=e.id(), entity=e.is_a(),
            predefined=getattr(e, "PredefinedType", None), object_type=getattr(e, "ObjectType", None),
            name=e.Name, parent=parent.GlobalId if parent is not None and parent.is_a("IfcElement") else None,
            psets=psets, class_refs=_class_refs(e), rep_types=_rep_types(e),
            V=np.zeros((0, 3)), F=np.zeros((0, 3), dtype=np.int64), _el=e)
    with_geom = [e for e in els if getattr(e, "Representation", None) is not None]
    if with_geom:
        s = ifcopenshell.geom.settings()
        s.set("use-world-coords", True)
        s.set("mesher-linear-deflection", deflection)
        it = ifcopenshell.geom.iterator(s, f, threads or max(1, multiprocessing.cpu_count() - 2), include=with_geom)
        if it.initialize():
            while True:
                sh = it.get()
                d = out.get(sh.id)
                if d is not None:
                    v = np.asarray(sh.geometry.verts, dtype=np.float64).reshape(-1, 3)
                    t = np.asarray(sh.geometry.faces, dtype=np.int64).reshape(-1, 3)
                    d["V"], d["F"] = v, t
                if not it.next():
                    break
        missing = sum(1 for e in with_geom if not len(out[e.id()]["F"]))
        if missing:
            info["warnings"].append("%d element(s) with a representation produced no triangles" % missing)
    info["elements"] = len(out)
    return list(out.values()), info
