# -*- coding: utf-8 -*-
"""Measurements of geometry: bbox, volume, area, length, solidity."""
from collections import OrderedDict

import Rhino
import Rhino.Geometry as rg
import scriptcontext as sc

UNIT_ABBR = {
    "Millimeters": "mm", "Centimeters": "cm", "Meters": "m", "Kilometers": "km",
    "Inches": "in", "Feet": "ft", "Microns": "um", "Yards": "yd", "None": "",
}


def unit_abbr():
    return UNIT_ABBR.get(sc.doc.ModelUnitSystem.ToString(), sc.doc.ModelUnitSystem.ToString())


def as_brep(g):
    if isinstance(g, rg.Brep):
        return g
    if isinstance(g, rg.Extrusion):
        return g.ToBrep(True)
    if isinstance(g, rg.Surface):
        return rg.Brep.CreateFromSurface(g)
    if isinstance(g, rg.SubD):
        return g.ToBrep(rg.SubDToBrepOptions.Default)
    return None


def naked_edge_count(brep):
    n = 0
    for e in brep.Edges:
        if e.Valence == rg.EdgeAdjacency.Naked:
            n += 1
    return n


def geom_stats(g):
    """Per-geometry measurements. Volume only for closed breps/meshes."""
    d = OrderedDict()
    d["type"] = type(g).__name__
    bb = g.GetBoundingBox(True)
    d["bbox"] = bbox_dict(bb)
    b = as_brep(g)
    if b is not None:
        d["solid"] = bool(b.IsSolid)
        d["faces"] = b.Faces.Count
        if not b.IsSolid:
            d["naked_edges"] = naked_edge_count(b)
        try:
            amp = rg.AreaMassProperties.Compute(b)
            if amp:
                d["area"] = amp.Area
        except Exception:
            pass
        if b.IsSolid:
            try:
                vmp = rg.VolumeMassProperties.Compute(b)
                if vmp:
                    d["volume"] = vmp.Volume
                    d["centroid"] = [vmp.Centroid.X, vmp.Centroid.Y, vmp.Centroid.Z]
            except Exception:
                pass
            d["inward"] = (b.SolidOrientation == rg.BrepSolidOrientation.Inward)
    elif isinstance(g, rg.Mesh):
        d["solid"] = bool(g.IsClosed)
        d["faces"] = g.Faces.Count
        if g.IsClosed:
            try:
                vmp = rg.VolumeMassProperties.Compute(g)
                if vmp:
                    d["volume"] = vmp.Volume
            except Exception:
                pass
    elif isinstance(g, rg.Curve):
        d["length"] = g.GetLength()
        d["closed"] = bool(g.IsClosed)
        d["planar"] = bool(g.IsPlanar(sc.doc.ModelAbsoluteTolerance))
    return d


def bbox_dict(bb):
    if not bb.IsValid:
        return None
    return OrderedDict([("min", _r3(bb.Min)), ("max", _r3(bb.Max)),
                        ("size", [_r(bb.Max.X - bb.Min.X), _r(bb.Max.Y - bb.Min.Y), _r(bb.Max.Z - bb.Min.Z)])])


def union_bbox(geoms):
    bb = rg.BoundingBox.Empty
    for g in geoms:
        bb.Union(g.GetBoundingBox(True))
    return bb


def model_metrics(m):
    parts = OrderedDict()
    all_g = []
    by_sem = OrderedDict()
    vol_total = 0.0
    for name, geoms in m.parts.items():
        if name == "_labels":
            continue
        all_g.extend(geoms)
        types = OrderedDict()
        vol, area, length, nsolid, nbrep = 0.0, 0.0, 0.0, 0, 0
        for g in geoms:
            s = geom_stats(g)
            types[s["type"]] = types.get(s["type"], 0) + 1
            vol += s.get("volume", 0.0) or 0.0
            area += s.get("area", 0.0) or 0.0
            length += s.get("length", 0.0) or 0.0
            if "solid" in s:
                nbrep += 1
                nsolid += 1 if s["solid"] else 0
        pd = OrderedDict([("count", len(geoms)), ("types", types),
                          ("bbox", bbox_dict(union_bbox(geoms)))])
        if vol:
            pd["volume"] = _r(vol)
        if area:
            pd["area"] = _r(area)
        if length:
            pd["length"] = _r(length)
        if nbrep:
            pd["solid"] = "%d/%d" % (nsolid, nbrep)
        sems = getattr(m, "semantics", {}).get(name, [])
        if any(sems):
            kinds = sorted(set(s or "-" for s in sems))
            pd["semantic"] = kinds[0] if len(kinds) == 1 else kinds
        for s in sems or [None] * len(geoms):
            by_sem[s or "-"] = by_sem.get(s or "-", 0) + 1
        parts[name] = pd
        vol_total += vol
    out = OrderedDict([
        ("units", unit_abbr()),
        ("objects", len(all_g)),
        ("bbox", bbox_dict(union_bbox(all_g)) if all_g else None),
        ("volume_total", _r(vol_total)),
        ("parts", parts),
    ])
    if any(k != "-" for k in by_sem):
        out["by_semantic"] = by_sem
    return out


def scene_metrics(objs):
    geoms = [o.Geometry for o in objs]
    bb = union_bbox(geoms) if geoms else rg.BoundingBox.Empty
    by_type = OrderedDict()
    for o in objs:
        k = o.ObjectType.ToString()
        by_type[k] = by_type.get(k, 0) + 1
    return OrderedDict([("units", unit_abbr()), ("objects", len(objs)), ("by_type", by_type),
                        ("bbox", bbox_dict(bb) if geoms else None)])


def _r(x):
    return round(float(x), 4)


def _r3(p):
    return [_r(p.X), _r(p.Y), _r(p.Z)]
