# -*- coding: utf-8 -*-
"""Job entry point. tools/rh.py writes job.json + a tiny launcher that claims the job and calls
main(job_path).

Contract with the host: the launcher atomically creates <out_dir>/claim ("started") before
anything else -- the host creates the same file with "cancelled" when it gives up waiting, so a
job runs exactly once or not at all. main() writes <out_dir>/result.json (atomically) when
finished -- always, whatever happens inside the job.
"""
import ast
import io
import json
import linecache
import os
import runpy
import sys
import time
import traceback
from collections import OrderedDict

import Rhino
import Rhino.Geometry as rg
import scriptcontext as sc

from . import core, views as _capture, metrics as _metrics

MAX_STDOUT = 20000
STICKY_NS = "rhx.cell_ns"
STICKY_UNDO = "rhx.undo_stack"


class _Tee(io.TextIOBase):
    """Collect script output while still echoing it to Rhino's command line."""

    def __init__(self, orig):
        self.orig = orig
        self.buf = io.StringIO()

    def write(self, s):
        self.buf.write(s)
        try:
            if self.orig is not None:
                self.orig.write(s)
        except Exception:
            pass
        return len(s)

    def flush(self):
        try:
            if self.orig is not None:
                self.orig.flush()
        except Exception:
            pass

    def text(self):
        return self.buf.getvalue()


def _history():
    try:
        return Rhino.RhinoApp.CommandHistoryWindowText or ""
    except Exception:
        return ""


def _write_json_atomic(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, ensure_ascii=False, default=str)
    os.replace(tmp, path)


def _norm_file(fn):
    if fn and fn.startswith("file:///"):
        fn = fn[8:].replace("/", os.sep)
    return fn


def _classify(fn, script):
    """'user' for the job script, cells and project modules (models/lib/...); 'rhx' for the bridge;
    'other' for stdlib/site-packages."""
    fn = _norm_file(fn) or ""
    if fn.startswith("<cell"):
        return "user"
    if fn.startswith("<"):
        return "other"
    n = os.path.normcase(os.path.abspath(fn))
    rhx_dir = os.path.normcase(os.path.dirname(os.path.abspath(__file__)))
    if n.startswith(rhx_dir) or "runpy" in n or "<frozen" in n:
        return "rhx"
    if script and n == script:
        return "user"
    root = os.path.normcase(core.PROJECT_ROOT) + os.sep
    skip = tuple(os.path.normcase(os.path.join(core.PROJECT_ROOT, d)) + os.sep
                 for d in (".rhx", "runs", os.path.join("tools", "rhino_side")))
    if n.startswith(root) and not n.startswith(skip):
        return "user"
    return "other"


def _format_error(etype, evalue, tb, job):
    script = os.path.normcase(os.path.abspath(job["script"])) if job.get("script") else None
    ext = traceback.extract_tb(tb)
    fl = [OrderedDict([("file", _norm_file(fr.filename)), ("line", fr.lineno), ("func", fr.name),
                       ("code", fr.line)]) for fr in ext]
    kinds = [_classify(fr.filename, script) for fr in ext]
    user = None
    for f, k in zip(fl, kinds):
        if k == "user":
            user = f        # deepest frame in user code (script, cell or project helper module)
    if isinstance(evalue, SyntaxError):
        user = OrderedDict([("file", _norm_file(evalue.filename)), ("line", evalue.lineno),
                            ("func", "<syntax>"), ("code", (evalue.text or "").rstrip())])
    if user is None:
        for f, k in reversed(list(zip(fl, kinds))):
            if k != "rhx":
                user = f
                break
    # Print from the first user frame on; drop bridge frames sandwiched between user frames,
    # keep trailing ones (they explain errors raised inside rhx helpers the user called).
    first_user = next((i for i, k in enumerate(kinds) if k == "user"), 0)
    last_user = max([i for i, k in enumerate(kinds) if k != "rhx"] or [-1])
    kept = [fr for i, fr in enumerate(ext) if i >= first_user and not (kinds[i] == "rhx" and i < last_user)]
    tb_text = "Traceback (most recent call last):\n" + "".join(traceback.format_list(kept)) + \
        "".join(traceback.format_exception_only(etype, evalue))
    return OrderedDict([("type", etype.__name__), ("message", str(evalue)), ("where", user),
                        ("frames", fl[-12:]), ("traceback", tb_text[-8000:])])


# --------------------------------------------------------------------------- undo bookkeeping

def _close_stale_undo():
    closed = []
    for _ in range(5):
        if not sc.doc.UndoRecordingIsActive:
            break
        sn = sc.doc.CurrentUndoRecordSerialNumber
        if not sc.doc.EndUndoRecord(sn):
            break
        closed.append(int(sn))
    return closed


def _undo_stack():
    st = sc.sticky.get(STICKY_UNDO)
    if st is None or st.get("doc") != sc.doc.RuntimeSerialNumber:
        st = {"doc": sc.doc.RuntimeSerialNumber, "entries": []}
        sc.sticky[STICKY_UNDO] = st
    return st["entries"]


def _fingerprint():
    """Cheap signature of the document content: objects (count + newest runtime serial; replaced or
    modified objects get new serials) and layers. Equal before/after a job = the job changed nothing,
    and Rhino drops its (empty) undo record -- so it must not be pushed on the rhx undo stack."""
    objs = core.all_objects(include_hidden=True)
    lay = 0
    for l in sc.doc.Layers:
        if not l.IsDeleted:
            lay = (lay * 31 + hash((l.FullPath, l.Color.ToArgb(), l.IsVisible, l.IsLocked))) & 0xFFFFFFFFFFFF
    return (len(objs), max([o.RuntimeSerialNumber for o in objs] or [0]), lay)


def _push_undo(ctx, first_serial, n_records, fp_before=None):
    """Remember undo records created by an rhx job: [first_serial, first_serial + n) and the
    document's next serial right after, so `undo` can tell whether anything happened since.
    Jobs that changed nothing are not recorded (Rhino keeps no undo step for them)."""
    if n_records <= 0:
        return
    if fp_before is not None and _fingerprint() == fp_before:
        return
    _undo_stack().append({"job": ctx.id, "serial": int(first_serial), "count": int(n_records),
                          "next_after": int(sc.doc.NextUndoRecordSerialNumber)})
    del _undo_stack()[:-50]
    ctx.report["undo_records"] = n_records


# --------------------------------------------------------------------------- job kinds

def _purge_project_modules():
    """Rhino's interpreter is persistent: drop cached modules that live in the project so
    edits to helper modules (models/lib/*.py etc.) take effect on the next run.

    NEVER touch '__main__' (Rhino runs the job launcher as __main__ from .rhx/jobs or runs/;
    deleting it breaks every later script compile until Rhino restarts) or other dunder modules.
    """
    root = os.path.normcase(core.PROJECT_ROOT) + os.sep
    skip_dirs = tuple(os.path.normcase(os.path.join(core.PROJECT_ROOT, d)) + os.sep
                      for d in (".rhx", "runs", os.path.join("tools", "rhino_side")))
    for k, mod in list(sys.modules.items()):
        if k.startswith("__") or k == "rhx" or k.startswith("rhx."):
            continue
        fn = getattr(mod, "__file__", None)
        if not fn or getattr(mod, "__spec__", None) is None:
            continue
        try:
            nfn = os.path.normcase(os.path.abspath(_norm_file(fn)))
            if nfn.startswith(root) and not nfn.startswith(skip_dirs):
                del sys.modules[k]
        except Exception:
            pass


def job_run(ctx):
    script = os.path.abspath(ctx.job["script"])
    _purge_project_modules()
    sdir = os.path.dirname(script)
    added = sdir not in sys.path
    if added:
        sys.path.insert(0, sdir)
    try:
        runpy.run_path(script, run_name="__main__")
    finally:
        if added and sdir in sys.path:
            sys.path.remove(sdir)
    if not ctx.models:
        ctx.note("script did not call rhx.model(); free-form run (no params/validation)")


def _cell_ns(reset=False):
    ns = None if reset else sc.sticky.get(STICKY_NS)
    if ns is None:
        import math
        import System
        import rhinoscriptsyntax as rs
        import rhx
        ns = {"__name__": "__rhx_cell__", "Rhino": Rhino, "rg": rg, "sc": sc, "rs": rs, "System": System,
              "rhx": rhx, "math": math}
        sc.sticky[STICKY_NS] = ns
    # refresh handles that may be stale after rhx reload / new document
    import rhx
    ns["rhx"] = rhx
    ns["doc"] = sc.doc
    return ns


def job_exec(ctx):
    code = ctx.job["code"]
    ns = _cell_ns(reset=bool(ctx.options.get("reset")))
    fname = "<cell %s>" % ctx.id
    lines = code.splitlines(True)
    linecache.cache[fname] = (len(code), None, lines, fname)
    tree = ast.parse(code, fname, "exec")
    last = None
    if tree.body and isinstance(tree.body[-1], ast.Expr):
        last = ast.Expression(tree.body.pop().value)
    exec(compile(tree, fname, "exec"), ns)
    if last is not None:
        val = eval(compile(last, fname, "eval"), ns)
        if val is not None:
            ctx.report["value"] = _short_repr(val)
            ns["_"] = val
    if ctx.capture_opts.get("enabled"):
        opts = dict(ctx.capture_opts)
        opts.pop("enabled", None)
        if not opts.get("focus"):
            opts["focus"] = "new" if core.new_objects(ctx) else "all"
        _capture.capture(**opts)


def _short_repr(v, limit=6000):
    try:
        if isinstance(v, (list, tuple)) and len(v) > 50:
            s = repr(list(v[:50]))[:-1] + ", ... (%d items)]" % len(v)
        else:
            s = repr(v)
    except Exception as e:
        s = "<unrepresentable %s: %s>" % (type(v).__name__, e)
    return s if len(s) <= limit else s[:limit] + " ...[truncated %d chars]" % (len(s) - limit)


def job_shot(ctx):
    opts = dict(ctx.capture_opts)
    opts.pop("enabled", None)
    _capture.capture(**opts)


def job_info(ctx):
    objs = core.find("all", include_hidden=True)
    rep = OrderedDict()
    rep["doc"] = OrderedDict([("name", sc.doc.Name), ("path", sc.doc.Path),
                              ("units", sc.doc.ModelUnitSystem.ToString()),
                              ("tolerance", sc.doc.ModelAbsoluteTolerance),
                              ("angle_tolerance_deg", sc.doc.ModelAngleToleranceDegrees),
                              ("modified", sc.doc.Modified)])
    rep["rhino"] = str(Rhino.RhinoApp.Version)
    vis = [o for o in objs if o.Visible]
    rep["scene"] = _metrics.scene_metrics(vis)
    rep["hidden_objects"] = len(objs) - len(vis)
    rep["selected"] = len([o for o in objs if o.IsSelected(False)])
    rep["user_objects"] = len([o for o in objs if not core.owned(o)])
    layers = []
    counts = {}
    for o in objs:
        counts[o.Attributes.LayerIndex] = counts.get(o.Attributes.LayerIndex, 0) + 1
    for lay in sc.doc.Layers:
        if lay.IsDeleted:
            continue
        c = counts.get(lay.Index, 0)
        if c or ctx.options.get("all_layers"):
            layers.append(OrderedDict([("path", lay.FullPath), ("objects", c),
                                       ("color", "#%02x%02x%02x" % (lay.Color.R, lay.Color.G, lay.Color.B)),
                                       ("visible", lay.IsVisible), ("locked", lay.IsLocked)]))
    rep["layers"] = layers
    scripts = OrderedDict()
    for o in objs:
        s = o.Attributes.GetUserString(core.TAG_SCRIPT)
        if s and core.owned(o):
            p = o.Attributes.GetUserString(core.TAG_PART) or "?"
            scripts.setdefault(s, OrderedDict())
            scripts[s][p] = scripts[s].get(p, 0) + 1
    rep["rhx_scripts"] = scripts
    if ctx.options.get("objects"):
        spec = ctx.options.get("spec") or "all"
        lst = []
        for o in core.find(spec, include_hidden=True)[: int(ctx.options.get("limit", 200))]:
            bb = o.Geometry.GetBoundingBox(True)
            lst.append(OrderedDict([
                ("id", str(o.Id)), ("name", o.Attributes.Name), ("type", o.ObjectType.ToString()),
                ("layer", sc.doc.Layers[o.Attributes.LayerIndex].FullPath),
                ("part", o.Attributes.GetUserString(core.TAG_PART)),
                ("script", o.Attributes.GetUserString(core.TAG_SCRIPT)),
                ("rhx_owned", core.owned(o)),
                ("visible", o.Visible),
                ("bbox", _metrics.bbox_dict(bb))]))
        rep["objects"] = lst
    ctx.report["info"] = rep


def job_ping(ctx):
    ctx.report["info"] = OrderedDict([("rhino", str(Rhino.RhinoApp.Version)), ("python", sys.version.split()[0]),
                                      ("doc", sc.doc.Name), ("units", sc.doc.ModelUnitSystem.ToString()),
                                      ("objects", len(core.all_objects())),
                                      ("main_ok", "__main__" in sys.modules),
                                      ("undo_active_at_start", ctx.report.get("_undo_active_at_start"))])


def job_clear(ctx):
    o = ctx.options
    next0 = sc.doc.NextUndoRecordSerialNumber
    fp0 = _fingerprint()
    rec = sc.doc.BeginUndoRecord("rhx clear %s" % ctx.id)
    try:
        if o.get("all"):
            n, user = core.clear("all", include_user=True)
        else:
            n, user = core.clear(o["spec"], include_user=bool(o.get("include_user")))
        if o.get("purge_layers"):
            scope = o.get("spec", "")[len("script:"):] if str(o.get("spec", "")).startswith("script:") else None
            ctx.report["purged_layers"] = _purge_empty_layers(scope)
    finally:
        if rec:
            sc.doc.EndUndoRecord(rec)
    _push_undo(ctx, rec or next0, 1 if rec else 0, fp0)
    ctx.report["deleted"] = n
    ctx.report["deleted_user_objects"] = user


def _purge_empty_layers(scope=None):
    """Delete empty layers that rhx created (stamped), deepest first, never the current layer.
    scope: only layers under that model/script root ('<scope>' and '<scope>::*')."""
    used = set(o.Attributes.LayerIndex for o in core.all_objects(include_hidden=True))
    cur = sc.doc.Layers.CurrentLayerIndex
    removed = []
    layers = sorted([l for l in sc.doc.Layers if not l.IsDeleted], key=lambda l: -l.FullPath.count("::"))
    for lay in layers:
        if lay.Index == cur or lay.Index in used or not core.is_rhx_layer(lay):
            continue
        if scope and not (lay.FullPath == scope or lay.FullPath.startswith(scope + "::")):
            continue
        if any(not c.IsDeleted for c in (lay.GetChildren() or [])):
            continue
        path = lay.FullPath
        if sc.doc.Layers.Delete(lay.Index, True):
            removed.append(path)
    return removed


def job_undo(ctx):
    """Undo the last rhx job(s) -- only if nothing else changed the document since (the user's
    edits or Rhino commands would otherwise be undone instead). --force skips that check."""
    n = int(ctx.options.get("steps", 1))
    force = bool(ctx.options.get("force"))
    stack = _undo_stack()
    done = 0
    expected_next = sc.doc.NextUndoRecordSerialNumber
    for step in range(n):
        if not force:
            if not stack:
                raise RuntimeError("no rhx job recorded for undo in this document (undone %d)" % done)
            top = stack[-1]
            if top["next_after"] != expected_next:
                raise RuntimeError(
                    "the document changed after rhx job %s (user edits or other commands), so the last undo "
                    "step is not an rhx job; undoing would revert someone else's change. Use "
                    "`rh.py clear --script <name>` instead, or pass --force-undo only if the user agrees "
                    "(undone %d)." % (top["job"], done))
        count = stack[-1]["count"] if stack and not force else 1
        ok = True
        for _ in range(count):
            ok = sc.doc.Undo() and ok
            # RhinoDoc.Undo() called from a script leaves an undo record open; close it or every
            # later BeginUndoRecord nests silently and later Undo() calls fail.
            _close_stale_undo()
        if not ok:
            break
        done += 1
        if stack and not force:
            expected_next = stack[-1]["serial"]   # the record before must end right where this one began
            stack.pop()
    ctx.report["undone"] = done


def job_save(ctx):
    path = os.path.abspath(ctx.options["path"])
    d = os.path.dirname(path)
    if d and not os.path.isdir(d):
        os.makedirs(d)
    opts = Rhino.FileIO.FileWriteOptions()
    ok = sc.doc.WriteFile(path, opts)
    if not ok:
        raise RuntimeError("RhinoDoc.WriteFile failed for %s" % path)
    ctx.report["saved"] = path


def job_export(ctx):
    """The submission as it would be exported now: OUT/geometry.obj (one `o` per component, metres) and
    OUT/submission.json (components with name, class, layer, closedness) -- rhx/export.py, the code the benchmark
    harness runs for the real submission."""
    from . import export as _export
    o = ctx.options
    classes = core.load_classes(o["classes"], ctx) if o.get("classes") else None
    res = _export.Exporter(sc.doc, {"classes": classes, "include_hidden": bool(o.get("include_hidden")),
                                    "tol_m": o.get("tol_m") or 0.001, "exporter": "tools/rh.py export"}
                           ).run(os.path.abspath(o["out_dir"]))
    res["out_dir"] = os.path.abspath(o["out_dir"])
    ctx.report["export"] = res


def job_cmd(ctx):
    cmd = ctx.options["command"]
    next0 = sc.doc.NextUndoRecordSerialNumber
    fp0 = _fingerprint()
    ok = Rhino.RhinoApp.RunScript(cmd, bool(ctx.options.get("echo", True)))
    _close_stale_undo()
    _push_undo(ctx, next0, sc.doc.NextUndoRecordSerialNumber - next0, fp0)
    ctx.report["command_ok"] = bool(ok)
    ctx.report["checks"].append(OrderedDict([("name", "command completed"), ("ok", bool(ok)),
                                             ("detail", cmd), ("kind", "auto")]))
    if ctx.capture_opts.get("enabled"):
        job_shot(ctx)


def job_log(ctx):
    n = int(ctx.options.get("lines", 60))
    ctx.report["log"] = "\n".join(_history().splitlines()[-n:])


HANDLERS = {"run": job_run, "exec": job_exec, "shot": job_shot, "info": job_info, "ping": job_ping,
            "clear": job_clear, "undo": job_undo, "save": job_save, "export": job_export, "cmd": job_cmd,
            "log": job_log}


# --------------------------------------------------------------------------- main

def main(job_path):
    with open(job_path, encoding="utf-8") as f:
        job = json.load(f)
    out_dir = job["out_dir"]
    with open(os.path.join(out_dir, "started"), "w") as f:
        f.write(str(time.time()))
    t0 = time.time()
    undo_active = bool(sc.doc.UndoRecordingIsActive)
    stale = _close_stale_undo()
    ctx = core.Ctx(job)
    core._set_current(ctx)
    ctx.report["_undo_active_at_start"] = undo_active
    if stale:
        ctx.warn("closed stale open undo record(s) %s left by an earlier script" % stale)
    hist0 = len(_history())
    tee_out, tee_err = _Tee(sys.stdout), _Tee(sys.stderr)
    old_out, old_err = sys.stdout, sys.stderr
    sys.stdout, sys.stderr = tee_out, tee_err
    status = "ok"
    # One undo step per modelling job, so `rh.py undo` reverts exactly the last run/cell.
    # (Not for cmd: Rhino commands manage their own undo records.)
    fp0 = _fingerprint() if job["kind"] in ("run", "exec") else None
    rec = sc.doc.BeginUndoRecord("rhx %s %s" % (job["kind"], ctx.id)) if job["kind"] in ("run", "exec") else 0
    # relative paths in scripts and cells mean the project folder, wherever Rhino was started from
    cwd0 = os.getcwd()
    try:
        if job.get("project_root") and os.path.isdir(job["project_root"]):
            os.chdir(job["project_root"])
        HANDLERS[job["kind"]](ctx)
    except BaseException:
        status = "error"
        et, ev, tb = sys.exc_info()
        ctx.report["error"] = _format_error(et, ev, tb, job)
    finally:
        try:
            os.chdir(cwd0)
        except OSError:
            pass
        if rec:
            sc.doc.EndUndoRecord(rec)
            _push_undo(ctx, rec, 1, fp0)
        sys.stdout, sys.stderr = old_out, old_err
    try:
        # free-form scripts that never captured: still show what changed
        if (job["kind"] == "run" and ctx.capture_opts.get("enabled", True) and not ctx.captured):
            newo = core.new_objects(ctx)
            if newo:
                opts = dict(ctx.capture_opts)
                opts.pop("enabled", None)
                opts.setdefault("focus", "new")
                opts.setdefault("isolate", True)
                _capture.capture(**opts)
        if job["kind"] == "run" and not ctx.models:
            ctx.report["metrics"] = _metrics.scene_metrics([o for o in core.new_objects(ctx) if o.Visible])
    except Exception as e:
        ctx.warn("post-run capture failed: %s: %s" % (type(e).__name__, e))
    out = tee_out.text()
    err = tee_err.text()
    ctx.report["stdout"] = out[-MAX_STDOUT:] if len(out) > MAX_STDOUT else out
    if len(out) > MAX_STDOUT:
        ctx.report["stdout_truncated"] = len(out) - MAX_STDOUT
    if err.strip():
        ctx.report["stderr"] = err[-MAX_STDOUT:]
    h = _history()
    ctx.report["rhino_log"] = h[hist0:][-6000:] if len(h) >= hist0 else h[-6000:]
    failed = [c for c in ctx.report["checks"] if not c["ok"]]
    if status == "ok" and failed:
        status = "failed"
    ctx.report["status"] = status
    ctx.report["new_objects"] = len(core.new_objects(ctx))
    ctx.report["doc_objects"] = len(core.all_objects())
    ctx.report["timing"]["total_s"] = round(time.time() - t0, 3)
    _write_json_atomic(os.path.join(out_dir, "result.json"), ctx.report)
    core._set_current(None)
    try:
        sc.doc.Views.Redraw()
        print("[rhx] %s %s -> %s (%d/%d checks) %s" % (job["kind"], ctx.id, status,
                                                        len(ctx.report["checks"]) - len(failed),
                                                        len(ctx.report["checks"]), out_dir))
    except Exception:
        pass
