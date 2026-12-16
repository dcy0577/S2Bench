"""Class vocabulary (input/classes.json): name normalisation and the class -> IFC entity mapping."""
import json
import re


def norm(name):
    """Comparison key for class names: case-insensitive; '_', '-' and whitespace are equivalent."""
    return " ".join(t for t in re.split(r"[\s_\-]+", str(name).strip().lower()) if t)


def split_ifc(spec):
    """'IfcSlab.FLOOR' -> ('IfcSlab', 'FLOOR'); None -> (None, None). For alternatives use ifc_options."""
    if not spec:
        return None, None
    ent, _, pre = str(spec).partition(".")
    return ent, (pre or None)


def ifc_options(spec):
    """'IfcDoor|IfcWindow' -> [('IfcDoor', None), ('IfcWindow', None)]; None -> []."""
    return [split_ifc(x.strip()) for x in str(spec).split("|") if x.strip()] if spec else []


class Vocabulary:
    def __init__(self, classes, dataset=None):
        self.dataset = dataset
        self.names = []
        self.ifc = {}
        self._by_norm = {}
        for c in classes:
            name = c["name"] if isinstance(c, dict) else str(c)
            key = norm(name)
            if key in self._by_norm:
                raise ValueError("class vocabulary: %r and %r collide after normalisation" % (self._by_norm[key], name))
            self._by_norm[key] = name
            self.names.append(name)
            self.ifc[name] = c.get("ifc") if isinstance(c, dict) else None

    @classmethod
    def load(cls, path):
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return cls(d["classes"] if isinstance(d, dict) else d, d.get("dataset") if isinstance(d, dict) else None)

    def resolve(self, raw):
        """Canonical class name for a tag value, or None."""
        if raw is None:
            return None
        return self._by_norm.get(norm(raw))

    def __contains__(self, name):
        return name in self.ifc

    def from_ifc(self, element):
        """Class whose IFC mapping fits an ifcopenshell entity instance best: (name | None, ambiguous: bool).

        Score: exact entity 2 / subtype 1, +1 if the mapping's predefined type equals the element's; a mapping
        with a predefined type that the element does not have is not a candidate. Ties go to the class named
        like the entity (IfcDoor -> door rather than doorframe); remaining ties are ambiguous -> None."""
        ent = element.is_a()
        pre = getattr(element, "PredefinedType", None)
        if pre == "USERDEFINED":
            pre = getattr(element, "ObjectType", None) or pre
        best, cands = None, []
        for i, name in enumerate(self.names):
            score = None
            for m_ent, m_pre in ifc_options(self.ifc.get(name)):
                try:
                    if not element.is_a(m_ent):
                        continue
                except Exception:  # noqa: BLE001 -- entity not in this schema (e.g. IFC4-only in an IFC2X3 file)
                    continue
                if m_pre and (pre or "").upper() != m_pre.upper():
                    continue
                sc = (2 if ent.lower() == m_ent.lower() else 1) + (1 if m_pre else 0)
                score = sc if score is None else max(score, sc)
            if score is None:
                continue
            if best is None or score > best:
                best, cands = score, [name]
            elif score == best:
                cands.append(name)
        if not cands:
            return None, False
        if len(cands) == 1:
            return cands[0], False
        named = [c for c in cands if norm(c) == norm(ent[3:] if ent.lower().startswith("ifc") else ent)]
        if len(named) == 1:
            return named[0], False
        return None, True
