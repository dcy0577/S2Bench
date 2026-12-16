#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""rh -- drive a live Rhino 8 from the command line (CodeAct bridge for Claude Code).

Every action is a small Python job executed *inside* Rhino through the `rhinocode` CLI.
`rhinocode script` is fire-and-forget (returns immediately, exit code always 0, no output),
so this tool writes job.json + a launcher, submits it, then waits for result.json written
by the Rhino-side runner (tools/rhino_side/rhx) and prints a compact text observation.

    python tools/rh.py status                       instances, busy state, ping
    python tools/rh.py start [--new]                launch Rhino + script server
    python tools/rh.py run models/x.py [--set k=v] [--views ...]   build + validate + screenshots
    python tools/rh.py exec "print(len(doc.Objects))"              CodeAct cell (persistent ns)
    python tools/rh.py shot [--views ...] [--focus part:legs]      screenshots of current doc
    python tools/rh.py info [--objects]             scene summary
    python tools/rh.py clear --script NAME | --spec SPEC | --all
    python tools/rh.py export OUT_DIR               the model as submitted -> OUT/geometry.obj + submission.json
    python tools/rh.py undo | save PATH | cmd "-_Command ..." | log | window | esc

Exit codes: 0 ok, 1 script error, 2 checks failed, 3 bridge/infra problem (Rhino not
reachable, timeout, busy, cancelled), 4 usage error (bad command line).
"""
import argparse
import ctypes
import glob
import json
import locale
import os
import re
import shutil
import subprocess
import sys
import time
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RHINO_SIDE = os.path.join(ROOT, "tools", "rhino_side")
RUNS = os.path.join(ROOT, "runs")
STATE = os.path.join(ROOT, ".rhx")
JOBS = os.path.join(STATE, "jobs")
KEEP_JOBS = int(os.environ.get("RHX_KEEP_JOBS") or 80)    # 0 = keep every job folder (benchmark runs log them all)
# Optional job budget (benchmark one-shot condition): RHX_BUDGET="run=1,exec=0,shot=0,cmd=0" limits how often each
# listed command may be used; the counts are kept in RHX_BUDGET_FILE. Unlisted commands are not limited.
BUDGET_KINDS = ("run", "exec", "shot", "cmd", "undo", "clear", "save", "start")

EXIT_OK, EXIT_ERROR, EXIT_FAILED, EXIT_INFRA, EXIT_USAGE = 0, 1, 2, 3, 4

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


class Infra(Exception):
    """Bridge problem (not a modelling error)."""


class Cancelled(Infra):
    """The job was withdrawn before Rhino started it (it will never run)."""


class Usage(Exception):
    """Bad command line."""


# --------------------------------------------------------------------------- processes / text

def _dec(b):
    """Decode child output leniently: UTF-8, else the console/ANSI code page, never raise."""
    if not b:
        return ""
    try:
        return b.decode("utf-8")
    except UnicodeDecodeError:
        pass
    encs = []
    try:
        cp = ctypes.windll.kernel32.GetConsoleOutputCP() if os.name == "nt" else 0
        if cp:
            encs.append("cp%d" % cp)
    except Exception:
        pass
    encs.append(locale.getpreferredencoding(False))
    for e in encs:
        try:
            return b.decode(e)
        except (UnicodeDecodeError, LookupError):
            continue
    return b.decode("latin-1", "replace")


def _run(cmd, timeout):
    cp = subprocess.run(cmd, capture_output=True, timeout=timeout,
                        creationflags=0x08000000 if os.name == "nt" else 0)
    return cp.returncode, _dec(cp.stdout), _dec(cp.stderr)


# --------------------------------------------------------------------------- rhino discovery

def _find_exe(env, name):
    p = os.environ.get(env)
    if p and os.path.isfile(p):
        return p
    programs = os.environ.get("ProgramW6432") or os.environ.get("ProgramFiles")
    cands = sorted(glob.glob(os.path.join(programs, "Rhino *", "System", name)), reverse=True) if programs else []
    for c in cands:
        if os.path.isfile(c):
            return c
    which = shutil.which(name.replace(".exe", ""))
    if which:
        return which
    raise Infra("%s not found. Install Rhino 8 or set %s to its full path." % (name, env))


def rhinocode():
    return _find_exe("RHX_RHINOCODE", "RhinoCode.exe")


def rhino_exe():
    return _find_exe("RHX_RHINO_EXE", "Rhino.exe")


def list_instances():
    """[(pid, pipe_id, doc)] of Rhino instances whose script server is running."""
    try:
        _, out, _ = _run([rhinocode(), "list"], timeout=20)
    except subprocess.TimeoutExpired:
        raise Infra("`rhinocode list` timed out")
    res = []
    for line in out.splitlines():
        m = re.match(r"\s*(\d+)\s+(rhinocode_remotepipe_\d+)\s*(.*)$", line)
        if m:
            res.append((int(m.group(1)), m.group(2), m.group(3).strip()))
    return res


def rhino_processes():
    """PIDs of running Rhino.exe processes (with or without script server)."""
    try:
        _, out, _ = _run(["tasklist", "/FI", "IMAGENAME eq Rhino.exe", "/FO", "CSV", "/NH"], timeout=20)
        pids = []
        for line in out.splitlines():
            parts = [p.strip('"') for p in line.split('","')]
            if len(parts) > 1 and parts[0].lower().startswith("rhino") and parts[1].isdigit():
                pids.append(int(parts[1]))
        return pids
    except Exception:
        return []


def pid_alive(pid):
    if not pid:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    k32 = ctypes.windll.kernel32
    h = k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    code = ctypes.c_ulong()
    ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
    k32.CloseHandle(h)
    return bool(ok) and code.value == 259  # STILL_ACTIVE


def _state():
    try:
        with open(os.path.join(STATE, "state.json"), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_state(st):
    os.makedirs(STATE, exist_ok=True)
    tmp = os.path.join(STATE, "state.json.%d.tmp" % os.getpid())
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, indent=1)
    os.replace(tmp, os.path.join(STATE, "state.json"))


def _explicit(args):
    return getattr(args, "rhino", None) or os.environ.get("RHX_RHINO")


def _pid_arg(v):
    """--rhino value -> int PID; accepts '1234' and 'rhinocode_remotepipe_1234'."""
    s = str(v).strip()
    if s.startswith("rhinocode_remotepipe_"):
        s = s[len("rhinocode_remotepipe_"):]
    if not s.isdigit():
        raise Usage("--rhino expects a Rhino PID (got %r)" % v)
    return int(s)


def _fmt_inst(inst):
    return ", ".join("pid %d%s" % (p, (" (%s)" % d) if d else "") for p, _, d in inst)


def _pinned():
    """The instance a benchmark harness started for this run (RHX_RHINO), None in interactive use."""
    try:
        return _pid_arg(os.environ["RHX_RHINO"]) if os.environ.get("RHX_RHINO") else None
    except Usage:
        return None


def _own():
    """In a benchmark run, the instances this run may use: the pinned one and every one `start` launched from this
    project. The other Rhino instances on the computer belong to other runs."""
    st = _state()
    return {int(p) for p in [_pinned(), st.get("default_pid")] + list(st.get("started") or []) if p}


def _mine(items):
    """Instances [(pid, pipe, doc)] or PIDs as a command may show them: in a benchmark run only this run's."""
    if _pinned() is None:
        return list(items)
    own = _own()
    return [x for x in items if (x[0] if isinstance(x, tuple) else x) in own]


def _not_mine(pid):
    own = ", ".join(map(str, sorted(_own())))
    return Infra("Rhino pid %d is not this run's instance (this run's: %s). The other Rhino instances on this "
                 "computer belong to other runs: never send them commands." % (pid, own))


def pick_instance(want=None):
    """Resolve the Rhino instance to talk to. Never guesses between several instances: with more
    than one script server running, --rhino PID is required. In a benchmark run (RHX_RHINO) only this
    run's instances (_own) can be addressed."""
    pinned = _pinned()
    wpid = _pid_arg(want) if want else None
    if wpid and pinned and wpid not in _own():
        raise _not_mine(wpid)
    inst = list_instances()
    if not inst and not (wpid and pinned):
        procs = rhino_processes()
        if procs:
            raise Infra("Rhino is running (pid %s) but no script server is listening. Ask the user to type "
                        "`StartScriptServer` in that Rhino (keeps their document), or run "
                        "`python tools/rh.py start --new` for a separate instance."
                        % ", ".join(map(str, procs)))
        raise Infra("Rhino is not running. Start it with: python tools/rh.py start")
    if wpid:
        for attempt in range(7):    # a busy script server can be missing from `rhinocode list` for a while
            for pid, pipe, doc in inst:
                if pid == wpid:
                    return pid, pipe
            if attempt == 6 or not pid_alive(wpid):
                break
            time.sleep(2)
            inst = list_instances()
        if pid_alive(wpid):
            raise Infra("Rhino instance %d is running but its script server does not answer (busy with a long job, "
                        "or a dialog is open%s): wait and retry; `python tools/rh.py window --rhino %d` shows its "
                        "windows.%s" % (wpid, "" if pinned else ", or no script server was started", wpid,
                                        "" if pinned else " Running script servers: %s" % (_fmt_inst(inst) or "none")))
        if pinned:
            raise Infra("your Rhino instance (pid %d) is gone: `python tools/rh.py start --new`, then pass --rhino "
                        "with its PID on every later command." % wpid)
        raise Infra("Rhino instance %d not found (no script server). Running: %s" % (wpid, _fmt_inst(inst) or "none"))
    if len(inst) > 1:
        raise Infra("several Rhino instances are running (%s): pass --rhino PID on every command "
                    "(the PID `start` printed for your instance)." % _fmt_inst(inst))
    pid, pipe, doc = inst[0]
    default = _state().get("default_pid")
    if default and default != pid and not pid_alive(default):
        raise Infra("your Rhino instance (pid %d) is gone; the only running one is pid %d%s, which may be "
                    "someone else's. If that is intended pass --rhino %d (or `rh.py start` to adopt it), "
                    "otherwise `rh.py start --new`." % (default, pid, (" (%s)" % doc) if doc else "", pid))
    return pid, pipe


# --------------------------------------------------------------------------- jobs

def _slug(s):
    s = re.sub(r"[^A-Za-z0-9_.-]+", "-", s).strip("-")
    return s[:40] or "job"


def _new_dir(base, name):
    t = time.time()
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(t))
    os.makedirs(base, exist_ok=True)
    i = 1
    while True:
        d = os.path.join(base, "%s_%s%s" % (stamp, _slug(name), "" if i == 1 else "-%d" % i))
        try:
            os.mkdir(d)        # atomic: concurrent callers can't get the same dir
            return d
        except FileExistsError:
            i += 1


def _prune_jobs():
    try:
        ds = sorted(glob.glob(os.path.join(JOBS, "*")))
        for d in ds[:-KEEP_JOBS]:
            shutil.rmtree(d, ignore_errors=True)
    except Exception:
        pass


LAUNCHER = '''#! python3
# rhx job launcher -- generated by tools/rh.py, safe to delete
import sys, os, json, traceback
_RHX = {rhx!r}
_JOB = {job!r}
_D = os.path.dirname(_JOB)


def _claim():
    # exactly-once: the host writes "cancelled" into the same file if it gives up waiting first
    try:
        fd = os.open(os.path.join(_D, "claim"), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False
    os.write(fd, b"started")
    os.close(fd)
    return True


def _fallback(status, typ, msg, tb=""):
    p = os.path.join(_D, "result.json")
    if os.path.exists(p):
        return
    r = {{"status": status, "kind": "launcher", "checks": [], "warnings": [],
          "error": {{"type": typ, "message": msg, "traceback": tb}}}}
    with open(p + ".tmp", "w", encoding="utf-8") as f:
        json.dump(r, f, indent=1)
    os.replace(p + ".tmp", p)


if not _claim():
    _fallback("cancelled", "Cancelled", "the host cancelled this job before Rhino started it")
else:
    try:
        if _RHX not in sys.path:
            sys.path.insert(0, _RHX)
        for _k in [k for k in list(sys.modules) if k == "rhx" or k.startswith("rhx.")]:
            del sys.modules[_k]
        import rhx.runner
        rhx.runner.main(_JOB)
    except BaseException:
        _fallback("error", "LauncherError", "rhx failed to load or crashed outside the job", traceback.format_exc())
'''


def _lock_path(pid):
    return os.path.join(STATE, "lock_%d.json" % pid)


def _read_json(p):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _rm(p):
    try:
        os.remove(p)
    except OSError:
        pass


def _claim_state(out_dir):
    try:
        with open(os.path.join(out_dir, "claim"), encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return None


def _late_summary(lk, res):
    """One paragraph about a job whose result nobody read (its rh.py timed out or was killed)."""
    parts = ["status %s" % res.get("status")]
    err = res.get("error") or {}
    if err:
        parts.append("error %s: %s" % (err.get("type"), str(err.get("message"))[:300]))
    failed = [c.get("name") for c in res.get("checks") or [] if not c.get("ok")]
    if failed:
        parts.append("failed checks: %s" % ", ".join(map(str, failed[:8])))
    if res.get("value") is not None:
        parts.append("Out %s" % str(res["value"])[:300])
    if "undone" in res:
        parts.append("undone %s" % res["undone"])
    return ("note: earlier job %s (%s) finished after its caller stopped waiting -- %s. Full result: %s\n"
            % (lk.get("id"), lk.get("kind"), "; ".join(parts), os.path.join(lk.get("out_dir", ""), "result.json")))


def _acquire_lock(pid, job_id, out_dir, kind, force):
    lp = _lock_path(pid)
    os.makedirs(STATE, exist_ok=True)
    for attempt in range(20):
        try:
            fd = os.open(lp, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, json.dumps({"id": job_id, "out_dir": out_dir, "t": time.time(), "kind": kind}).encode("utf-8"))
            os.close(fd)
            return
        except (FileExistsError, PermissionError):   # PermissionError: Windows, file pending deletion
            lk = _read_json(lp)
            if lk is None:          # being written / deleted: give it a moment
                time.sleep(0.1)
                continue
            res_p = os.path.join(lk.get("out_dir", ""), "result.json")
            age = time.time() - lk.get("t", 0)
            done = os.path.exists(res_p)
            if done or _claim_state(lk.get("out_dir", "")) == "cancelled" or age > 3600 or force:
                # remove the stale lock only if it is still the one we inspected
                tmp = "%s.%d.%d.stale" % (lp, os.getpid(), attempt)
                try:
                    os.replace(lp, tmp)
                except OSError:
                    continue
                cur = _read_json(tmp) or {}
                if cur.get("id") != lk.get("id"):
                    try:
                        os.replace(tmp, lp)   # someone else's fresh lock: put it back
                    except OSError:
                        pass
                    time.sleep(0.1)
                    continue
                _rm(tmp)
                if done:
                    late = _read_json(res_p) or {}
                    sys.stderr.write(_late_summary(lk, late))
                continue
            raise Infra("Rhino %d is still busy with job %s (submitted %ds ago, no result yet). It may be "
                        "computing, stuck in a modal dialog, or hung. Check with `python tools/rh.py window "
                        "--rhino %d`; pass --force to submit anyway." % (pid, lk.get("id"), age, pid))
    raise Infra("could not acquire the job lock for Rhino %d" % pid)


def _release_lock(pid, job_id):
    lp = _lock_path(pid)
    lk = _read_json(lp)
    if lk and lk.get("id") == job_id:
        _rm(lp)


def _mark_lock_timed_out(pid, job_id):
    lp = _lock_path(pid)
    lk = _read_json(lp)
    if lk and lk.get("id") == job_id:
        lk["timed_out"] = True
        try:
            with open(lp, "w", encoding="utf-8") as f:
                json.dump(lk, f)
        except OSError:
            pass


def submit(kind, args, out_dir, script=None, code=None, params=None, params_raw=None, capture=None,
           options=None):
    pid, pipe = pick_instance(_explicit(args))
    job_id = os.path.basename(out_dir)
    job = {
        "id": job_id, "kind": kind, "out_dir": out_dir,
        "script": os.path.abspath(script) if script else None, "code": code,
        "params": params or {}, "params_raw": params_raw or {},
        "capture": capture or {"enabled": False}, "options": options or {},
        "project_root": ROOT, "submitted": time.time(), "rhino_pid": pid,
    }
    job_path = os.path.join(out_dir, "job.json")
    with open(job_path, "w", encoding="utf-8") as f:
        json.dump(job, f, indent=1, ensure_ascii=False)
    if script:      # per-iteration code snapshot: the script as it was when this job ran
        try:
            shutil.copyfile(script, os.path.join(out_dir, "script_snapshot.py"))
        except OSError:
            pass
    launcher = os.path.join(out_dir, "_launch.py")
    with open(launcher, "w", encoding="utf-8", newline="\n") as f:   # NB: no BOM, or Rhino ignores '#! python3'
        f.write(LAUNCHER.format(rhx=RHINO_SIDE, job=job_path))
    _acquire_lock(pid, job_id, out_dir, kind, getattr(args, "force", False))
    keep_lock = False
    try:
        try:
            try:
                rc, out, err = _run([rhinocode(), "--rhino", pipe, "script", launcher], timeout=30)
            except subprocess.TimeoutExpired:
                raise Infra("`rhinocode script` did not return within 30s (pipe blocked?)")
            if out.strip() or err.strip():
                sys.stderr.write("[rhinocode] %s %s\n" % (out.strip(), err.strip()))
            cancel_after = getattr(args, "cancel_after", None) if kind == "cmd" else None
            res = wait_result(out_dir, pid, getattr(args, "timeout", 100), getattr(args, "start_timeout", 30),
                              cancel_after=cancel_after)
        except Cancelled:
            raise
        except (Infra, KeyboardInterrupt) as e:
            # Whatever made us stop waiting: a job that has not started yet must never run later
            # behind the caller's back -- withdraw it atomically. If it already started, keep the
            # instance marked busy so the next command reports its late result.
            if _try_cancel(out_dir):
                if isinstance(e, KeyboardInterrupt):
                    raise
                raise Cancelled("%s -- the job had not started and was CANCELLED (it will not run; safe to "
                                "retry)." % e)
            if _claim_state(out_dir) == "started" and not os.path.exists(os.path.join(out_dir, "result.json")):
                keep_lock = True
                _mark_lock_timed_out(pid, job_id)
            raise
    finally:
        if not keep_lock:
            _release_lock(pid, job_id)
    res.setdefault("_out_dir", out_dir)
    res["_pid"] = pid
    return res


def _try_cancel(out_dir):
    """Atomically mark a job cancelled; False if Rhino already claimed it (it is running/ran)."""
    try:
        fd = os.open(os.path.join(out_dir, "claim"), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except (FileExistsError, PermissionError):
        return False
    os.write(fd, b"cancelled")
    os.close(fd)
    return True


def wait_result(out_dir, pid, timeout, start_timeout, cancel_after=None):
    rp = os.path.join(out_dir, "result.json")
    claim = os.path.join(out_dir, "claim")
    start_timeout = min(start_timeout, timeout)
    t0 = time.time()
    delay = 0.05
    started = False
    escaped = False
    while True:
        if os.path.exists(rp):
            for _ in range(20):
                try:
                    with open(rp, encoding="utf-8") as f:
                        res = json.load(f)
                    if escaped:
                        res.setdefault("warnings", []).append(
                            "still blocked after %ss -> rh.py pressed Escape (the macro left a prompt "
                            "unanswered or opened a dialog)" % cancel_after)
                    return res
                except (ValueError, OSError):
                    time.sleep(0.05)
            raise Infra("result.json unreadable: %s" % rp)
        started = started or os.path.exists(claim)
        el = time.time() - t0
        if started and cancel_after and not escaped and el > cancel_after:
            post_escape(pid)
            escaped = True
        if not pid_alive(pid):
            raise Infra("Rhino (pid %d) exited while running the job -- crash? Start a fresh instance with "
                        "`python tools/rh.py start --new` (and pass its PID with --rhino)." % pid)
        if not started and el > start_timeout:
            if _try_cancel(out_dir):   # withdraw the job atomically -- it must not run later
                raise Cancelled("Rhino did not pick up the job within %ds, so it was CANCELLED and will not "
                                "run (safe to retry). Rhino is probably busy (running command, modal dialog, "
                                "long computation) or its script server stopped. Look with `python tools/rh.py "
                                "window --rhino %d`; `rh.py esc --rhino %d` cancels a command waiting for "
                                "input." % (start_timeout, pid, pid))
            started = True      # it started at the last moment: keep waiting for it
        if el > timeout:
            raise Infra("job STARTED but no result after %ds: it is still computing or hung (Rhino's UI is "
                        "blocked meanwhile), and its result will be reported by the next command. Wait, or "
                        "look with `python tools/rh.py window --rhino %d`. Job dir: %s" % (timeout, pid, out_dir))
        time.sleep(delay)
        delay = min(delay * 1.5, 0.3)


# --------------------------------------------------------------------------- rendering

def _f(x):
    try:
        x = float(x)
    except Exception:
        return str(x)
    if x == 0:
        return "0"
    if abs(x) >= 1e6 or abs(x) < 1e-3:
        return "%.3g" % x
    if abs(x) >= 100:
        return "%d" % round(x)
    return ("%.3f" % x).rstrip("0").rstrip(".")


def _fm(x):
    """Custom metric formatting: keep the precision the script reported (up to 6 significant digits)."""
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return json.dumps(x, ensure_ascii=False)
    if isinstance(x, int):
        return str(x)
    return "%.6g" % x


def _vol(v, u):
    s = "%s %s3" % (_f(v), u)
    if u == "mm" and v >= 1e6:
        s += " (%s m3)" % _f(v / 1e9)
    if u == "cm" and v >= 1e4:
        s += " (%s m3)" % _f(v / 1e6)
    return s


def _status_word(res):
    return {"ok": "OK", "failed": "CHECKS FAILED", "error": "ERROR"}.get(res.get("status"), str(res.get("status")))


def _indent(text, n=2, limit=None):
    lines = (text or "").rstrip().splitlines()
    cut = 0
    if limit and len(lines) > limit:
        cut = len(lines) - limit
        lines = lines[-limit:]
    pre = " " * n
    out = []
    if cut:
        out.append(pre + "... (%d earlier lines omitted)" % cut)
    out.extend(pre + l for l in lines)
    return "\n".join(out)


def _t(c, v):
    s = c.get("s")
    if s is None:
        return ""
    if v or s >= 2.0:
        return "  [%.1fs]" % s
    return ""


def render(res, args, title):
    v = getattr(args, "verbose", False)
    L = []
    timing = res.get("timing") or {}
    tparts = ["%s %s" % (str(k).replace("_s", ""), _f(val)) for k, val in timing.items() if k != "total_s"]
    L.append("=== rhx %s -> %s   %.2fs%s" % (title, _status_word(res), timing.get("total_s", 0) or 0,
                                            ("  (" + ", ".join(tparts) + ")") if tparts else ""))
    L.append("dir     %s" % res.get("_out_dir"))
    if res.get("params"):
        ps = ", ".join("%s=%s" % (k, json.dumps(val, ensure_ascii=False)) for k, val in res["params"].items())
        L.append("params  " + (ps if len(ps) < 600 or v else ps[:600] + " ..."))
    if res.get("cleared_previous"):
        L.append("cleared %s objects from the previous run of this script" % res["cleared_previous"])
    err = res.get("error")
    if err:
        w = err.get("where") or {}
        L.append("ERROR   %s: %s" % (err.get("type"), err.get("message")))
        if w:
            L.append("  at %s:%s in %s:  %s" % (_rel(w.get("file")), w.get("line"), w.get("func"),
                                                (w.get("code") or "").strip()))
        tb = err.get("traceback", "")
        L.append(_indent(tb, 4, None if v else 14))
    checks = res.get("checks") or []
    if checks:
        failed = [c for c in checks if not c.get("ok")]
        L.append("checks  %d/%d passed%s" % (len(checks) - len(failed), len(checks),
                                            ("  -- %d FAILED" % len(failed)) if failed else ""))
        for c in failed:
            L.append("  FAIL  %s: %s%s" % (c.get("name"), c.get("detail", ""), _t(c, v)))
        passed = [c for c in checks if c.get("ok")]
        if v:
            for c in passed:
                L.append("  pass  %s: %s%s" % (c.get("name"), c.get("detail", ""), _t(c, v)))
        elif passed:
            user = [c for c in passed if c.get("kind") != "auto"]
            auto = [c for c in passed if c.get("kind") == "auto"]
            for c in user:
                L.append("  pass  %s: %s%s" % (c.get("name"), c.get("detail", ""), _t(c, v)))
            if auto:
                L.append("  pass  (auto, %d) %s" % (len(auto), ", ".join(str(c.get("name")) for c in auto)))
    warns = res.get("warnings") or []
    if warns:
        L.append("warnings (%d)" % len(warns))
        for w in warns:
            L.append("  - " + str(w))
    for n in res.get("notes") or []:
        L.append("note    " + str(n))
    met = res.get("metrics") or {}
    if met:
        u = met.get("units", "")
        bb = met.get("bbox") or {}
        size = bb.get("size") if bb else None
        line = "metrics %s objects" % met.get("objects")
        if size:
            line += " | bbox %s x %s x %s %s" % (_f(size[0]), _f(size[1]), _f(size[2]), u)
            line += " | min %s max %s" % ([_f(c) for c in bb["min"]], [_f(c) for c in bb["max"]])
        if met.get("volume_total"):
            line += " | solid volume " + _vol(met["volume_total"], u)
        L.append(line.replace("'", ""))
        parts = met.get("parts") or {}
        if parts:
            w = max(len(k) for k in parts) + 1
            for k, p in parts.items():
                types = ",".join("%s%s" % (t, ("x%d" % c) if c > 1 else "") for t, c in p.get("types", {}).items())
                s = p.get("bbox", {}).get("size") if p.get("bbox") else None
                seg = "  %-*s %3d  %-18s" % (w, k, p.get("count", 0), types)
                if s:
                    seg += " %s x %s x %s" % (_f(s[0]), _f(s[1]), _f(s[2]))
                if p.get("solid"):
                    seg += "  solid %s" % p["solid"]
                if p.get("volume"):
                    seg += "  vol " + _vol(p["volume"], u)
                if p.get("length"):
                    seg += "  len %s" % _f(p["length"])
                if p.get("semantic"):
                    sem = p["semantic"]
                    seg += "  class " + (sem if isinstance(sem, str) else "/".join(sem))
                L.append(seg)
        if met.get("by_semantic"):
            L.append("  classes " + ", ".join("%s %d" % kv for kv in met["by_semantic"].items())
                     + ("  (vocabulary: %s)" % ", ".join(res["classes"]) if res.get("classes") else ""))
        by_type = met.get("by_type")
        if by_type:
            L.append("  types " + ", ".join("%s %d" % kv for kv in by_type.items()))
    cm = res.get("custom_metrics") or {}
    if cm:
        L.append("custom  " + ", ".join("%s=%s" % (k, _fm(val)) for k, val in cm.items()))
    if "command_ok" in res:
        L.append("command %s" % ("completed" if res["command_ok"] else
                                 "FAILED/cancelled (unanswered prompt? dialog? see rhino command line below)"))
    if res.get("value") is not None:
        L.append("Out     " + str(res["value"]))
    out = (res.get("stdout") or "").strip()
    if out:
        L.append("stdout")
        L.append(_indent(out, 2, None if v else 60))
    if res.get("stderr"):
        L.append("stderr")
        L.append(_indent(res["stderr"], 2, 30))
    rl = (res.get("rhino_log") or "").strip()
    if rl and (v or getattr(args, "rhino_log", False) or res.get("kind") in ("cmd",)):
        L.append("rhino command line")
        L.append(_indent(rl, 2, None if v else 40))
    if "new_objects" in res and res.get("kind") in ("exec", "cmd"):
        L.append("doc     %s new/changed objects, %s total" % (res.get("new_objects"), res.get("doc_objects")))
    if res.get("sheet") or res.get("shots"):
        L.append("images")
        if res.get("sheet"):
            L.append("  sheet  %s   <- Read this" % res["sheet"])
        for s in res.get("extra_sheets") or []:
            L.append("  sheet  %s" % s)
        shots = res.get("shots") or []
        if shots:
            L.append("  views  %s\\{%s}" % (os.path.dirname(shots[0]), ", ".join(os.path.basename(s) for s in shots)))
    return "\n".join(L)


def _rel(p):
    try:
        return os.path.relpath(p, ROOT) if p and not p.startswith("<") else p
    except ValueError:
        return p


def _exit_for(res):
    if res.get("kind") == "launcher" and res.get("status") != "ok":
        return EXIT_INFRA
    return {"ok": EXIT_OK, "failed": EXIT_FAILED, "error": EXIT_ERROR}.get(res.get("status"), EXIT_INFRA)


def _emit(res, args, title):
    if getattr(args, "json", False):
        print(json.dumps(res, indent=1, ensure_ascii=False))
    else:
        print(render(res, args, title))
    return _exit_for(res)


# --------------------------------------------------------------------------- capture options

def split_views(s):
    """Split a --views list on commas that start a new token (every token starts with a letter;
    'dir:1,-2,-0.5' keeps its numeric commas)."""
    return [t.strip(" ,") for t in re.split(r",\s*(?=[A-Za-z])", s) if t.strip(" ,")]


def capture_opts(args, enabled):
    o = {"enabled": bool(enabled)}
    if getattr(args, "views", None):
        o["views"] = split_views(args.views)
    if getattr(args, "focus", None):
        o["focus"] = args.focus if len(args.focus) > 1 else args.focus[0]
    if getattr(args, "isolate", False):
        o["isolate"] = True
    if getattr(args, "context", False):
        o["isolate"] = False
    if getattr(args, "size", None):
        o["size"] = int(args.size)
    if getattr(args, "mode", None):
        o["mode"] = args.mode
    if getattr(args, "grid", False):
        o["grid"] = True
    if getattr(args, "no_sheet", False):
        o["sheet"] = False
    if getattr(args, "no_labels", False):
        o["labels"] = False
    if getattr(args, "zoom", None):
        z = [c for c in re.split(r"[,\s]+", args.zoom.strip()) if c]
        try:
            o["zoom"] = [float(c) for c in z]
        except ValueError:
            raise Usage("--zoom expects x,y,z,r numbers (got %r)" % args.zoom)
        if len(o["zoom"]) != 4:
            raise Usage("--zoom expects 4 numbers x,y,z,r (got %r)" % args.zoom)
    return o


def _parse_sets(sets):
    out = {}
    for s in sets or []:
        if "=" not in s:
            raise Usage("--set expects key=value, got %r" % s)
        k, val = s.split("=", 1)
        out[k.strip()] = val     # raw string; typed by the param's default on the Rhino side
    return out


# --------------------------------------------------------------------------- commands

def cmd_run(args):
    script = os.path.abspath(args.script)
    if not os.path.isfile(script):
        raise Usage("script not found: %s" % script)
    params = {}
    try:
        if args.params:
            params.update(json.loads(args.params))
        if args.params_file:
            params.update(json.loads(_read_text_file(args.params_file)))
    except ValueError as e:
        raise Usage("--params/--params-file is not valid JSON (%s). From PowerShell, inner double quotes "
                    "are stripped: use --params-file or --set k=v instead." % e)
    raw = _parse_sets(args.set)
    name = os.path.splitext(os.path.basename(script))[0]
    out_dir = _new_dir(RUNS, args.name or name)
    res = submit("run", args, out_dir, script=script, params=params, params_raw=raw,
                 capture=capture_opts(args, not args.no_shots), options={})
    if args.save and res.get("status") in ("ok", "failed"):
        sres = submit("save", args, _new_dir(JOBS, "save"), options={"path": os.path.join(out_dir, "model.3dm")})
        res.setdefault("notes", []).append("saved " + str(sres.get("saved", "?")) if sres.get("status") == "ok"
                                           else "save failed: %s" % (sres.get("error") or {}).get("message"))
    return _emit(res, args, "run %s" % name)


def _read_text_file(path):
    """Read a user file (cell / params): UTF-8 (with or without BOM) or UTF-16 with BOM (what
    PowerShell 5.1 `Out-File` / `>` writes). Problems are usage errors, not bridge bugs."""
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError as e:
        raise Usage("cannot read %s: %s" % (path, e.strerror or e))
    try:
        if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
            return data.decode("utf-16")
        return data.decode("utf-8-sig")
    except UnicodeError as e:
        raise Usage("cannot decode %s (%s) -- save it as UTF-8" % (path, e))


def _read_stdin():
    data = sys.stdin.buffer.read()
    try:
        code = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        code = data.decode(locale.getpreferredencoding(False), "replace")
    return code.lstrip("\ufeff")


def cmd_exec(args):
    if args.file:
        code = _read_text_file(args.file)
    elif args.code == "-" or args.code is None:
        code = _read_stdin()
    else:
        code = args.code
    base = RUNS if args.shot else JOBS
    out_dir = _new_dir(base, "cell")
    res = submit("exec", args, out_dir, code=code, capture=capture_opts(args, args.shot),
                 options={"reset": args.reset})
    if base == JOBS:
        _prune_jobs()
    return _emit(res, args, "exec")


def cmd_shot(args):
    out_dir = _new_dir(RUNS, args.name or "shot")
    res = submit("shot", args, out_dir, capture=capture_opts(args, True))
    return _emit(res, args, "shot")


def cmd_info(args):
    out_dir = _new_dir(JOBS, "info")
    res = submit("info", args, out_dir, options={"objects": args.objects or bool(args.spec),
                                                 "spec": args.spec, "limit": args.limit,
                                                 "all_layers": args.all_layers})
    _prune_jobs()
    if args.json or res.get("status") != "ok":
        return _emit(res, args, "info")
    info = res.get("info") or {}
    d = info.get("doc", {})
    sc_ = info.get("scene", {})
    L = ["=== rhx info  (Rhino %s, pid %s)" % (info.get("rhino"), res.get("_pid")),
         "doc     %s | units %s | tol %s | modified %s" % (d.get("path") or d.get("name") or "(untitled)",
                                                         d.get("units"), d.get("tolerance"), d.get("modified"))]
    bb = sc_.get("bbox")
    L.append("scene   %s visible objects (%s hidden, %s selected, %s not created by rhx)%s" % (
        sc_.get("objects"), info.get("hidden_objects"), info.get("selected"), info.get("user_objects"),
        (" | bbox %s x %s x %s %s, min %s" % (_f(bb["size"][0]), _f(bb["size"][1]), _f(bb["size"][2]),
                                              sc_.get("units"), [_f(c) for c in bb["min"]])) if bb else ""))
    if sc_.get("by_type"):
        L.append("types   " + ", ".join("%s %d" % kv for kv in sc_["by_type"].items()))
    if info.get("rhx_scripts"):
        L.append("models  (objects created by rhx scripts/cells)")
        for s, parts in info["rhx_scripts"].items():
            L.append("  %s: %s" % (s, ", ".join("%s x%d" % kv for kv in parts.items())))
    if info.get("layers"):
        L.append("layers")
        for l in info["layers"]:
            flags = ("" if l["visible"] else " hidden") + (" locked" if l["locked"] else "")
            L.append("  %-40s %4d  %s%s" % (l["path"], l["objects"], l["color"], flags))
    for o in info.get("objects") or []:
        s = (o.get("bbox") or {}).get("size")
        L.append("  %s  %-10s %-24s %-28s %s%s%s" % (o["id"][:8], o["type"], (o.get("name") or "")[:24],
                                                     o["layer"][:28], ("%s x %s x %s" % tuple(_f(c) for c in s)) if s else "",
                                                     "" if o.get("visible") else " (hidden)",
                                                     "" if o.get("rhx_owned") else " [user]"))
    print("\n".join(L))
    return EXIT_OK


def cmd_clear(args):
    if not (args.all or args.script or args.spec):
        raise Usage("clear: give --script NAME, --spec SPEC or --all")
    opts = {"all": args.all, "purge_layers": args.purge_layers, "include_user": args.include_user}
    if args.script:
        opts["spec"] = "script:" + args.script
    elif args.spec:
        opts["spec"] = args.spec
    res = submit("clear", args, _new_dir(JOBS, "clear"), options=opts)
    _prune_jobs()
    if res.get("status") == "ok" and not args.json:
        print("=== rhx clear -> deleted %s objects (%s of them user objects)%s (undo with `rh.py undo`)" % (
            res.get("deleted"), res.get("deleted_user_objects", 0),
            ("; purged layers: %s" % res.get("purged_layers")) if res.get("purged_layers") else ""))
        return EXIT_OK
    return _emit(res, args, "clear")


def cmd_undo(args):
    res = submit("undo", args, _new_dir(JOBS, "undo"), options={"steps": args.steps, "force": args.force_undo})
    _prune_jobs()
    if res.get("status") == "ok" and not args.json:
        print("=== rhx undo -> %s/%s steps undone" % (res.get("undone"), args.steps))
        return EXIT_OK
    return _emit(res, args, "undo")


def cmd_save(args):
    res = submit("save", args, _new_dir(JOBS, "save"), options={"path": os.path.abspath(args.path)})
    _prune_jobs()
    if res.get("status") == "ok" and not args.json:
        print("=== rhx save -> %s" % res.get("saved"))
        return EXIT_OK
    return _emit(res, args, "save")


def cmd_export(args):
    """The model as it would be submitted now -> OUT/geometry.obj + OUT/submission.json (same exporter as the
    benchmark harness), for checking it against the scan in host Python."""
    classes = None
    if not args.no_classes:
        classes = args.classes or os.path.join(ROOT, "input", "classes.json")
        if not os.path.isfile(classes):
            if args.classes:
                raise Usage("--classes %s: file not found" % args.classes)
            classes = None
    out = os.path.abspath(args.out_dir)
    res = submit("export", args, _new_dir(JOBS, "export"),
                 options={"out_dir": out, "classes": os.path.abspath(classes) if classes else None,
                          "include_hidden": args.include_hidden, "tol_m": args.tolerance_mm / 1000.0})
    _prune_jobs()
    if res.get("status") != "ok" or args.json:
        return _emit(res, args, "export")
    e = res.get("export") or {}
    try:
        with open(os.path.join(out, "submission.json"), encoding="utf-8") as f:
            man = json.load(f)
    except (OSError, ValueError):
        man = {}
    comps = man.get("components") or []
    by_cls = {}
    for c in comps:
        by_cls[c.get("class") or "(no class)"] = by_cls.get(c.get("class") or "(no class)", 0) + 1
    warn = (man.get("export") or {}).get("warnings") or []
    print("=== rhx export -> %s" % _rel(out))
    print("components %d, triangles %d, open meshes %d, failed %d; model units %s (x%g -> metres)"
          % (e.get("components", 0), e.get("triangles", 0), e.get("open", 0), e.get("failed", 0),
             e.get("model_units"), e.get("metres_per_unit") or 1))
    print("classes    %s%s" % (", ".join("%s %d" % kv for kv in sorted(by_cls.items())),
                               "" if classes else "  (no class specification: tags taken as written)"))
    if e.get("skipped"):
        print("skipped    %s  (not submitted)" % json.dumps(e["skipped"]))
    for w in warn[:20]:
        print("warning    %s" % w)
    print("files      %s (one `o cNNNNN` per component, metres, Z up), %s (component list: id, name, class, "
          "layer, closed)" % (_rel(os.path.join(out, "geometry.obj")), _rel(os.path.join(out, "submission.json"))))
    return EXIT_OK if e.get("components") and not e.get("failed") else EXIT_FAILED


def cmd_cmd(args):
    res = submit("cmd", args, _new_dir(RUNS if args.shot else JOBS, "cmd"),
                 options={"command": args.command, "echo": True}, capture=capture_opts(args, args.shot))
    _prune_jobs()
    return _emit(res, args, "cmd")


def cmd_log(args):
    res = submit("log", args, _new_dir(JOBS, "log"), options={"lines": args.lines})
    _prune_jobs()
    if res.get("status") == "ok" and not args.json:
        print(res.get("log", ""))
        return EXIT_OK
    return _emit(res, args, "log")


def cmd_status(args):
    try:
        exe = rhinocode()
    except Infra as e:
        print("rhinocode: NOT FOUND -- %s" % e)
        return EXIT_INFRA
    pinned = _pinned()
    all_procs = rhino_processes()
    inst, procs = _mine(list_instances()), _mine(all_procs)
    hidden = len(all_procs) - len(procs)
    print("rhinocode  %s" % exe)
    print("rhino.exe  processes: %s%s" % (", ".join(map(str, procs)) or "none",
                                          "  (+%d of other runs, not shown)" % hidden if hidden else ""))
    if not inst:
        if pinned and procs:
            p = pinned if pinned in procs else procs[0]
            print("script server: your instance (pid %d) does not answer -> busy with a long job or a dialog: wait "
                  "and retry, `python tools/rh.py window --rhino %d`" % (p, p))
        elif pinned:
            print("script server: your Rhino instance (pid %d) is gone -> `python tools/rh.py start --new`, then "
                  "--rhino with its PID on every command" % pinned)
        elif procs:
            print("script server: none listening -> ask the user to type StartScriptServer in Rhino "
                  "(keeps their document), or `python tools/rh.py start --new` for a separate instance")
        else:
            print("script server: none (Rhino not running) -> `python tools/rh.py start`")
        return EXIT_INFRA
    default = _state().get("default_pid")
    for pid, pipe, doc in inst:
        lk = _read_json(_lock_path(pid))
        busy = ""
        if lk and not os.path.exists(os.path.join(lk.get("out_dir", ""), "result.json")):
            busy = "  BUSY with %s (%ds)" % (lk.get("id"), time.time() - lk.get("t", 0))
        print("instance   pid %d  %s%s%s%s" % (pid, pipe, ("  doc %s" % doc) if doc else "",
                                             "  (default)" if pid == default else "", busy))
    if len(inst) > 1 and not _explicit(args):
        print("several instances: pass --rhino PID on every command")
        return EXIT_OK
    try:
        res = submit("ping", args, _new_dir(JOBS, "ping"))
        i = res.get("info") or {}
        print("ping       OK  pid %s | Rhino %s | Python %s | doc %s | units %s | %s objects" % (
            res.get("_pid"), i.get("rhino"), i.get("python"), i.get("doc") or "(untitled)", i.get("units"),
            i.get("objects")))
        _prune_jobs()
        return EXIT_OK
    except Infra as e:
        print("ping       FAILED: %s" % e)
        return EXIT_INFRA


def cmd_start(args):
    inst = list_instances()
    pinned = _pinned()
    if not args.new and pinned:
        mine = _mine(inst)
        if mine:
            print("already running: %s (this run's; pass --rhino PID on every command, or `start --new`)"
                  % _fmt_inst(mine))
            args.rhino = str(pinned if pinned in [p for p, _, _ in mine] else mine[0][0])
            return cmd_status(args)
        if pid_alive(pinned):
            raise Infra("your Rhino instance (pid %d) is running but its script server does not answer (busy with a "
                        "long job, or a dialog is open): wait and retry; `python tools/rh.py window --rhino %d` shows "
                        "its windows." % (pinned, pinned))
        raise Infra("your Rhino instance (pid %d) is gone: `python tools/rh.py start --new`, then pass --rhino with "
                    "its PID on every later command." % pinned)
    if not args.new:
        if len(inst) == 1:
            pid = inst[0][0]
            default = _state().get("default_pid")
            if default and default != pid and not _explicit(args):
                raise Infra("the only running Rhino (pid %d) is not this project's recorded instance (pid %d, %s). "
                            "It may be someone else's: `rh.py start --new` for your own, or `rh.py start --rhino %d` "
                            "to adopt it deliberately." % (pid, default, "alive" if pid_alive(default) else "gone", pid))
            st = _state()
            st["default_pid"] = pid
            _save_state(st)
            print("already running: pid %d (this project's instance; use --new for a separate one)" % pid)
            args.rhino = str(pid)
            return cmd_status(args)
        if len(inst) > 1:
            print("already running: %s -- pass --rhino PID on every command, or `start --new`" % _fmt_inst(inst))
            return EXIT_OK
        procs = rhino_processes()
        if procs:
            raise Infra("Rhino is running (pid %s) without a script server. Ask the user to type "
                        "`StartScriptServer` in it (keeps their document), or `rh.py start --new` for a "
                        "separate instance." % ", ".join(map(str, procs)))
    before = set(p for p, _, _ in inst)
    exe = rhino_exe()
    flags = 0
    if os.name == "nt":
        flags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    # Rhino only honours /runscript="..." with literal quotes, so build the command line by hand
    # (subprocess.list2cmdline would escape them).
    cmdline = '"%s" /nosplash' % exe
    if args.template is None:
        cmdline += " /notemplate"
    cmdline += ' /runscript="_StartScriptServer"'
    if args.file:
        cmdline += ' "%s"' % os.path.abspath(args.file)
    p = subprocess.Popen(cmdline, creationflags=flags, close_fds=True)
    print("launched Rhino pid %d; waiting for its script server ..." % p.pid)
    t0 = time.time()
    pid = None
    while time.time() - t0 < args.wait:
        listed = [ipid for ipid, _, _ in list_instances()]
        if p.pid in listed:     # match the process we launched (other agents may start instances concurrently)
            pid = p.pid
            break
        if not pid_alive(p.pid):
            # Rhino may hand off to another process; only then accept a single new unknown instance
            fresh = [ipid for ipid in listed if ipid not in before]
            if len(fresh) == 1:
                pid = fresh[0]
                break
            raise Infra("Rhino exited during start-up (license dialog closed? crash?)")
        time.sleep(1.0)
    if not pid:
        raise Infra("script server did not appear within %ds. Rhino may be showing a dialog (license, "
                    "update, recovery) -- check `python tools/rh.py window --rhino %d`, or type "
                    "StartScriptServer in Rhino." % (args.wait, p.pid))
    st = _state()
    st["started"] = sorted(set(st.get("started") or []) | {pid})
    if not pid_alive(st.get("default_pid")) or not args.new:
        st["default_pid"] = pid
    _save_state(st)
    others = [q for q in before if q != pid]
    print("script server up: pid %d" % pid)
    if others and pinned:
        print("other Rhino instances are running on this computer: pass --rhino %d on EVERY command" % pid)
    elif others:
        print("other instances are running (%s): pass --rhino %d on EVERY command"
              % (", ".join(map(str, others)), pid))
    args.rhino = str(pid)
    return cmd_status(args)


def cmd_kill(args):
    pinned = _pinned()
    if args.rhino or pinned:
        pid = _pid_arg(args.rhino) if args.rhino else pinned
        if pinned and pid not in _own():
            raise Usage("Rhino pid %d is not this run's instance -- refusing to kill it" % pid)
        procs = rhino_processes()
        if pid not in procs:
            raise Usage("pid %d is not a running Rhino.exe (running Rhino: %s) -- refusing to kill it"
                        % (pid, ", ".join(map(str, _mine(procs))) or "none"))
        pipe = "rhinocode_remotepipe_%d" % pid
    else:
        procs = rhino_processes()
        if len(procs) > 1:
            raise Usage("several Rhino processes are running (%s): kill needs an explicit --rhino PID"
                        % ", ".join(map(str, procs)))
        pid, pipe = pick_instance(None)
    if not args.yes:
        print("refusing: this closes Rhino pid %d and DISCARDS unsaved work. Ask the user, then "
              "re-run with --yes." % pid)
        return EXIT_INFRA
    # graceful first: Exit without saving (works even when the Python engine is wedged)
    try:
        _run([rhinocode(), "--rhino", pipe, "command", "_-Exit _No"], timeout=20)
    except Exception:
        pass
    t0 = time.time()
    while pid_alive(pid) and time.time() - t0 < 10:
        time.sleep(0.5)
    how = "exited"
    if pid_alive(pid):
        _run(["taskkill", "/PID", str(pid), "/F"], timeout=20)
        how = "force-killed"
    _rm(_lock_path(pid))
    st = _state()
    if st.get("default_pid") == pid:
        st.pop("default_pid", None)
        _save_state(st)
    print("Rhino pid %d %s" % (pid, how))
    return EXIT_OK


# --------------------------------------------------------------------------- self-test

def cmd_selftest(args):
    """End-to-end check of the bridge: ping, exec state/errors, undo safety, user-object protection,
    validator detection, capture (sections, dir: views), example model, engine health."""
    results = []

    def ok(name, cond, detail=""):
        results.append((bool(cond), name, detail))
        print("  %s  %s%s" % ("PASS" if cond else "FAIL", name, ("  -- " + str(detail)) if detail and not cond else ""))

    stale = []

    def job(kind, base=JOBS, label=None, **kw):
        try:
            r = submit(kind, args, _new_dir(base, "selftest-" + (label or kind)), **kw)
        except Infra as e:
            r = {"status": "infra", "error": {"type": "Infra", "message": str(e)}}
        for w in r.get("warnings") or []:
            if "stale open undo record" in str(w):
                stale.append(str(w))
        return r

    print("=== rhx selftest")
    r = job("ping")
    ok("ping", r.get("status") == "ok", (r.get("error") or {}).get("message"))
    if r.get("status") != "ok":
        print("=== selftest FAILED: bridge not reachable")
        return EXIT_INFRA
    job("exec", code="_rhx_selftest = 41")
    r = job("exec", code="_rhx_selftest + 1")
    ok("exec: namespace persists between cells", r.get("value") == "42", "got %r" % r.get("value"))
    r = job("exec", code="x = 1\n1/0")
    w = (r.get("error") or {}).get("where") or {}
    ok("exec: errors report type + cell line", r.get("status") == "error" and w.get("line") == 2
       and (r.get("error") or {}).get("type") == "ZeroDivisionError", "got %r" % (r.get("error") or {}).get("type"))
    r = job("exec", code="'\u6905\u5b50 L\u00e4nge'")
    ok("exec: non-ASCII code round-trips", r.get("value") == repr("\u6905\u5b50 L\u00e4nge"), "got %r" % r.get("value"))

    job("exec", code="rhx.add(rg.Sphere(rg.Point3d(0, 0, -5000), 10), part='selftest_probe')")
    r = job("undo", options={"steps": 1})
    r2 = job("exec", code="len(rhx.find('part:selftest_probe'))")
    ok("undo: one job == one undo step", r.get("undone") == 1 and r2.get("value") == "0",
       "undone=%r remaining=%r" % (r.get("undone"), r2.get("value")))

    # a change made outside rhx (as if by the user): undo must refuse, clear must protect it.
    # Poll with `info` jobs -- they create no undo records of their own.
    def user_points():
        rr = job("info", options={"objects": True, "spec": "type:point", "limit": 100000})
        return set(o["id"] for o in (rr.get("info") or {}).get("objects") or [] if not o.get("rhx_owned"))

    job("exec", code="rhx.add(rg.Sphere(rg.Point3d(0, 0, -5000), 10), part='selftest_probe')")
    before = user_points()
    pid, pipe = pick_instance(_explicit(args))
    _run([rhinocode(), "--rhino", pipe, "command", "_Point 0,0,-9000"], timeout=20)
    new = set()
    for _ in range(40):
        new = user_points() - before
        if new:
            break
        time.sleep(0.25)
    if not new:
        ok("external change for undo/clear tests", False, "the external _Point command created nothing")
    else:
        job("exec", code="len(rhx.find('all'))")   # a read-only job in between must not unlock undo
        r = job("undo", options={"steps": 1})
        ok("undo: refuses when the document changed outside rhx", r.get("status") == "error"
           and "changed after" in str((r.get("error") or {}).get("message")), str(r.get("error") or r.get("undone")))
        r = job("clear", options={"spec": "type:point"})
        ok("clear: refuses to delete user objects", r.get("status") == "error"
           and "did not create" in str((r.get("error") or {}).get("message")), str(r.get("error") or r.get("deleted")))
        for gid in new:      # remove exactly the point this test created
            job("clear", options={"spec": "id:" + gid, "include_user": True})
    r = job("clear", options={"spec": "part:selftest_probe"})
    ok("clear: deletes rhx objects", r.get("status") == "ok" and r.get("deleted") == 1, str(r.get("deleted")))

    script = os.path.join(ROOT, "tests", "selftest_checks.py")
    r = job("run", base=RUNS, label="checks", script=script,
            capture={"enabled": True, "views": split_views("iso_sw,sec:z=30@iso_sw,dir:1,-2,-0.5:xray,top:ghostly,")})
    checks = r.get("checks") or []
    bad = []
    n_exp = 0
    for c in checks:
        if c["name"].startswith("EXPECT PASS"):
            n_exp += 1
            if not c["ok"]:
                bad.append("%s -> FAIL (%s)" % (c["name"], c.get("detail")))
        elif c["name"].startswith("EXPECT FAIL"):
            n_exp += 1
            if c["ok"]:
                bad.append("%s -> PASS (%s)" % (c["name"], c.get("detail")))
        elif not c["ok"]:
            bad.append("auto check failed: %s" % c["name"])
    ok("validator: %d expectation checks match" % n_exp, not bad and n_exp >= 40 and r.get("status") == "failed",
       "; ".join(bad) or "status %s, error %s" % (r.get("status"), r.get("error")))
    ok("capture: sheet + section + dir: view written, bad token skipped", r.get("sheet") and os.path.isfile(r["sheet"])
       and len(r.get("shots") or []) == 3 and any("ghostly" in str(w) for w in r.get("warnings") or []),
       str(r.get("warnings")))
    job("clear", options={"spec": "script:selftest_checks", "purge_layers": True})

    r = job("run", base=RUNS, label="pavilion", script=os.path.join(ROOT, "models", "example_pavilion.py"),
            capture={"enabled": True})
    ok("example_pavilion: all checks pass", r.get("status") == "ok",
       "status %s; failed: %s" % (r.get("status"), [c["name"] for c in r.get("checks") or [] if not c["ok"]]))
    exp_dir = _new_dir(JOBS, "selftest-export-out")
    r = job("export", options={"out_dir": exp_dir, "classes": None, "tol_m": 0.001})
    comps, n_obj = [], None
    try:
        with open(os.path.join(exp_dir, "submission.json"), encoding="utf-8") as f:
            comps = json.load(f)["components"]
        with open(os.path.join(exp_dir, "geometry.obj"), encoding="utf-8") as f:
            n_obj = sum(1 for line in f if line[:2] == "o ")
    except (OSError, ValueError, KeyError) as e:
        n_obj = "%s: %s" % (type(e).__name__, e)
    pav = [c for c in comps if str(c.get("layer")).startswith("example_pavilion")]
    ok("export: pavilion written as closed meshes (geometry.obj + submission.json)",
       r.get("status") == "ok" and pav and all(c["closed"] for c in pav) and n_obj == len(comps),
       "status %s, pavilion components %d of %d, obj objects %s, error %s"
       % (r.get("status"), len(pav), len(comps), n_obj, r.get("error")))
    r = job("exec", code="import sys; '__main__' in sys.modules")
    ok("engine healthy (__main__ intact)", r.get("value") == "True", str(r.get("error") or r.get("value")))
    r = job("ping")
    ok("no undo record left open between jobs", (r.get("info") or {}).get("undo_active_at_start") is False and not stale,
       "; ".join(stale) or "undo active at start of ping")
    _prune_jobs()
    n_bad = len([x for x in results if not x[0]])
    print("=== selftest %s: %d/%d passed" % ("OK" if not n_bad else "FAILED", len(results) - n_bad, len(results)))
    return EXIT_OK if not n_bad else EXIT_FAILED


# --------------------------------------------------------------------------- window / escape (host side)

def _rhino_windows(pids):
    """Visible top-level windows of the given processes: (hwnd, title, pid, w, h, x, y, minimized)."""
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    wins = []
    EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(h, l):
        p = wintypes.DWORD()
        user32.GetWindowThreadProcessId(h, ctypes.byref(p))
        if p.value in pids and user32.IsWindowVisible(h):
            n = user32.GetWindowTextLengthW(h)
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(h, buf, n + 1)
            r = wintypes.RECT()
            user32.GetWindowRect(h, ctypes.byref(r))
            w, hh = r.right - r.left, r.bottom - r.top
            iconic = bool(user32.IsIconic(h))
            if (w > 40 and hh > 30) or iconic:
                wins.append((h, buf.value, p.value, w, hh, r.left, r.top, iconic))
        return True

    user32.EnumWindows(EnumProc(cb), 0)
    return wins


def post_escape(pid, times=2):
    """Press Escape in Rhino (PostMessage, no focus change): cancels a command that is waiting
    for input, e.g. an incomplete `cmd` macro or a script stuck in a Get* prompt."""
    if os.name != "nt":
        return 0
    user32 = ctypes.windll.user32
    n = 0
    for h, title, p, w, hh, x, y, iconic in _rhino_windows([pid]):
        for _ in range(times):
            user32.PostMessageW(h, 0x0100, 0x1B, 0x00010001)   # WM_KEYDOWN VK_ESCAPE
            user32.PostMessageW(h, 0x0101, 0x1B, 0xC0010001)   # WM_KEYUP
        n += 1
    return n


def _target_pids(args):
    """Rhino processes for esc/window without querying the (possibly blocked) script servers:
    --rhino, RHX_RHINO, this project's default instance, or the only Rhino.exe; --all for every one (in a
    benchmark run: every one of this run)."""
    procs = _mine(rhino_processes())
    if not procs:
        raise Infra("no Rhino process running" + (" of this run" if _pinned() else ""))
    if getattr(args, "all", False):
        return procs
    want = _explicit(args)
    if want:
        pid = _pid_arg(want)
        if _pinned() and pid not in _own():
            raise _not_mine(pid)
        if pid not in procs:
            raise Usage("Rhino pid %d is not running (running: %s)" % (pid, ", ".join(map(str, procs))))
        return [pid]
    if len(procs) == 1:
        return procs
    raise Usage("several Rhino processes are running (%s): pass --rhino PID of yours (or --all)"
                % ", ".join(map(str, procs)))


def cmd_esc(args):
    for pid in _target_pids(args):
        n = post_escape(pid)
        print("=== rhx esc -> pressed Escape in %d window(s) of Rhino pid %d" % (n, pid))
    return EXIT_OK


def cmd_window(args):
    """Screenshot Rhino's own top-level windows (main UI + any dialogs) via PrintWindow.
    Diagnoses modal dialogs / hangs that block jobs. Works even when the window is covered."""
    if os.name != "nt":
        raise Infra("window capture is Windows-only")
    pids = _target_pids(args)
    user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass
    wins = _rhino_windows(pids)
    out_dir = _new_dir(RUNS, "window")
    print("=== rhx window -> %d top-level Rhino window(s)" % len(wins))
    for i, (h, title, pid, w, hh, x, y, iconic) in enumerate(wins):
        if iconic:
            print("  [%d] pid %d  '%s'  MINIMIZED (cannot capture; restore with --restore)" % (i, pid, title))
            if args.restore:
                user32.ShowWindow(h, 4)  # SW_SHOWNOACTIVATE: restore without stealing focus
                print("       restored")
            continue
        path = os.path.join(out_dir, "window_%d_%d.png" % (pid, i))
        _print_window(h, w, hh, path, user32, gdi32)
        print("  [%d] pid %d  '%s'  %dx%d at (%d,%d)  -> %s" % (i, pid, title, w, hh, x, y, path))
    if len([w for w in wins if not w[7]]) > len(pids):
        print("  more windows than instances: a dialog may be open and blocking scripts.")
    return EXIT_OK


def _print_window(hwnd, w, h, path, user32, gdi32):
    from ctypes import wintypes
    hdc = user32.GetWindowDC(hwnd)
    mdc = gdi32.CreateCompatibleDC(hdc)
    bmp = gdi32.CreateCompatibleBitmap(hdc, w, h)
    gdi32.SelectObject(mdc, bmp)
    user32.PrintWindow(hwnd, mdc, 2)  # PW_RENDERFULLCONTENT

    class BIH(ctypes.Structure):
        _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                    ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                    ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                    ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                    ("biClrImportant", wintypes.DWORD)]

    bih = BIH()
    bih.biSize = ctypes.sizeof(BIH)
    bih.biWidth, bih.biHeight, bih.biPlanes, bih.biBitCount = w, -h, 1, 32
    buf = ctypes.create_string_buffer(w * h * 4)
    gdi32.GetDIBits(mdc, bmp, 0, h, buf, ctypes.byref(bih), 0)
    gdi32.DeleteObject(bmp)
    gdi32.DeleteDC(mdc)
    user32.ReleaseDC(hwnd, hdc)
    raw = buf.raw
    try:
        from PIL import Image
        Image.frombuffer("RGBA", (w, h), raw, "raw", "BGRA", 0, 1).convert("RGB").save(path)
    except ImportError:
        _write_png(path, w, h, raw)


def _write_png(path, w, h, bgra):
    import struct
    import zlib
    rows = []
    for y in range(h):
        row = bgra[y * w * 4:(y + 1) * w * 4]
        rgb = bytearray(w * 3)
        rgb[0::3], rgb[1::3], rgb[2::3] = row[2::4], row[1::4], row[0::4]
        rows.append(b"\x00" + bytes(rgb))

    def chunk(t, d):
        c = struct.pack(">I", len(d)) + t + d
        return c + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)

    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(b"".join(rows), 6)) + chunk(b"IEND", b""))


# --------------------------------------------------------------------------- argparse

class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        sys.stderr.write("%s: error: %s\n" % (self.prog, message))
        sys.exit(EXIT_USAGE)


def _add_common(p):
    p.add_argument("--rhino", help="target instance PID (required when several instances run; env RHX_RHINO)")
    p.add_argument("--timeout", type=float, default=100, help="seconds to wait for the result (default 100; keep the Bash tool timeout above it)")
    p.add_argument("--start-timeout", type=float, default=30,
                   help="seconds for Rhino to pick up the job before it is cancelled (default 30)")
    p.add_argument("--force", action="store_true", help="submit even if a previous job looks unfinished")
    p.add_argument("--json", action="store_true", help="print raw result JSON")
    p.add_argument("-v", "--verbose", action="store_true", help="show passing check details + timings, full logs")
    p.add_argument("--rhino-log", action="store_true", help="also print Rhino's command-line output for the job")


def _add_capture(p):
    p.add_argument("--views", help="comma list, e.g. iso_sw,top,front:ghosted,sec:z=1500,dir:1,-2,-0.5 (see the workspace tool manual)")
    p.add_argument("--focus", action="append", help="object spec to frame: part:legs part:legs[2] layer:Walls name:x* new sel id:..")
    p.add_argument("--isolate", action="store_true", help="hide everything outside --focus while capturing "
                                                              "(default for `run`)")
    p.add_argument("--context", action="store_true", help="`run`: keep the rest of the document visible in images")
    p.add_argument("--zoom", help="close-up: frame a cube of half-size r around a point, 'x,y,z,r'")
    p.add_argument("--no-labels", action="store_true", help="hide TextDot labels in the images")
    p.add_argument("--size", type=int, help="capture width px (default 1000)")
    p.add_argument("--mode", help="default display mode: shaded|ghosted|xray|wire|arctic|technical|pen|rendered")
    p.add_argument("--grid", action="store_true", help="show construction grid/axes")
    p.add_argument("--no-sheet", action="store_true", help="skip the contact sheet")


def build_parser():
    ap = _Parser(prog="rh.py", description=__doc__.split("\n\n")[0],
                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True, parser_class=_Parser)

    p = sub.add_parser("status", help="instances, busy state, ping")
    _add_common(p)
    p.set_defaults(fn=cmd_status)

    p = sub.add_parser("start", help="launch Rhino with its script server (or adopt the running one)")
    _add_common(p)
    p.add_argument("--new", action="store_true", help="start another instance even if one is running")
    p.add_argument("--wait", type=float, default=90)
    p.add_argument("--template", help="(reserved) use Rhino's default template instead of /notemplate")
    p.add_argument("--file", help=".3dm to open")
    p.set_defaults(fn=cmd_start)

    p = sub.add_parser("run", help="run a model script (template) -> checks, metrics, screenshots")
    _add_common(p)
    _add_capture(p)
    p.add_argument("script")
    p.add_argument("--set", action="append", metavar="K=V", help="param override (parsed by the param's type)")
    p.add_argument("--params", help="JSON dict of param overrides")
    p.add_argument("--params-file", help="JSON file of param overrides")
    p.add_argument("--no-shots", action="store_true")
    p.add_argument("--save", action="store_true", help="also write runs/<id>/model.3dm")
    p.add_argument("--name", help="run dir label (default: script name)")
    p.set_defaults(fn=cmd_run)

    p = sub.add_parser("exec", help="run a Python cell inside Rhino (persistent namespace)")
    _add_common(p)
    _add_capture(p)
    p.add_argument("code", nargs="?", help="code string, or '-' for stdin")
    p.add_argument("-f", "--file", help="read the cell from a file (best for non-ASCII / PowerShell)")
    p.add_argument("--reset", action="store_true", help="fresh namespace")
    p.add_argument("--shot", action="store_true", help="capture views afterwards (frames new objects)")
    p.set_defaults(fn=cmd_exec)

    p = sub.add_parser("shot", help="capture the current document from several angles")
    _add_common(p)
    _add_capture(p)
    p.add_argument("--name", help="run dir label")
    p.set_defaults(fn=cmd_shot)

    p = sub.add_parser("info", help="document / scene summary")
    _add_common(p)
    p.add_argument("--objects", action="store_true", help="list objects")
    p.add_argument("--spec", help="object spec for --objects (default all)")
    p.add_argument("--limit", type=int, default=200)
    p.add_argument("--all-layers", action="store_true", help="include empty layers")
    p.set_defaults(fn=cmd_info)

    p = sub.add_parser("clear", help="delete objects (one undo step); never user objects unless --include-user")
    _add_common(p)
    p.add_argument("--script", help="objects created by this model script")
    p.add_argument("--spec", help="object spec, e.g. part:debug, script:cells")
    p.add_argument("--all", action="store_true", help="EVERY object in the document (user's too) -- ask first")
    p.add_argument("--include-user", action="store_true", help="allow deleting objects rhx did not create")
    p.add_argument("--purge-layers", action="store_true", help="also delete empty layers rhx created (script's own with --script)")
    p.set_defaults(fn=cmd_clear)

    p = sub.add_parser("undo", help="undo the last rhx job(s); refuses if the document changed since")
    _add_common(p)
    p.add_argument("--steps", type=int, default=1)
    p.add_argument("--force-undo", action="store_true", help="undo the last document change(s) whoever made them")
    p.set_defaults(fn=cmd_undo)

    p = sub.add_parser("save", help="write a .3dm copy of the document")
    _add_common(p)
    p.add_argument("path")
    p.set_defaults(fn=cmd_save)

    p = sub.add_parser("export", help="the model as it would be submitted -> OUT/geometry.obj + submission.json")
    _add_common(p)
    p.add_argument("out_dir", help="output folder (created; existing files there are replaced)")
    p.add_argument("--classes", help="class specification (default input/classes.json if it exists)")
    p.add_argument("--no-classes", action="store_true", help="keep class tags as written, no vocabulary check")
    p.add_argument("--include-hidden", action="store_true", help="also hidden objects / objects on off layers")
    p.add_argument("--tolerance-mm", type=float, default=1.0, help="max mesh-to-surface deviation (default 1 mm)")
    p.set_defaults(fn=cmd_export)

    p = sub.add_parser("cmd", help="run a Rhino command macro (use -_Dash forms: no dialogs!)")
    _add_common(p)
    _add_capture(p)
    p.add_argument("command")
    p.add_argument("--shot", action="store_true")
    p.add_argument("--cancel-after", type=float, default=20,
                   help="press Escape if the command is still blocked after N s (default 20; 0 = never)")
    p.set_defaults(fn=cmd_cmd)

    p = sub.add_parser("log", help="tail of Rhino's command-line history")
    _add_common(p)
    p.add_argument("-n", "--lines", type=int, default=60)
    p.set_defaults(fn=cmd_log)

    p = sub.add_parser("selftest", help="end-to-end test of the bridge, checks and capture")
    _add_common(p)
    p.set_defaults(fn=cmd_selftest)

    p = sub.add_parser("esc", help="press Escape in Rhino (cancel a command stuck waiting for input)")
    p.add_argument("--rhino", help="PID")
    p.add_argument("--all", action="store_true", help="every Rhino process")
    p.set_defaults(fn=cmd_esc)

    p = sub.add_parser("window", help="screenshot Rhino's UI windows (diagnose dialogs/hangs)")
    p.add_argument("--rhino", help="PID")
    p.add_argument("--all", action="store_true", help="every Rhino process")
    p.add_argument("--restore", action="store_true", help="un-minimize Rhino windows (no focus steal)")
    p.set_defaults(fn=cmd_window)

    p = sub.add_parser("kill", help="close a Rhino instance (needs --yes; loses unsaved work)")
    p.add_argument("--rhino")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(fn=cmd_kill)
    return ap


VALUE_OPTS = ("--zoom", "--views", "--focus", "--rhino", "--timeout", "--start-timeout", "--size", "--mode",
              "--set", "--params", "--params-file", "--name", "--cancel-after", "--steps", "--lines",
              "--limit", "--spec", "--script", "--file", "--wait", "--template", "-f", "-n")


def _prep_argv(argv):
    """Make option values that start with '-' (e.g. `--zoom -500,0,900,200`) unambiguous by joining
    them as `--opt=value`; and for `cmd`, move a single-token Rhino dash macro (`-_Render`, which
    argparse would take for an option) behind '--' so it is taken verbatim."""
    out, i = [], 0
    while i < len(argv):
        tok = argv[i]
        if tok in VALUE_OPTS and i + 1 < len(argv) and argv[i + 1].startswith("-") and tok.startswith("--"):
            out.append("%s=%s" % (tok, argv[i + 1]))
            i += 2
            continue
        out.append(tok)
        i += 1
    if not out or out[0] != "cmd":
        return out
    head, macro, skip = [out[0]], None, False
    for tok in out[1:]:
        if skip:
            head.append(tok)
            skip = False
            continue
        if tok in VALUE_OPTS:
            head.append(tok)
            skip = True
            continue
        if macro is None and tok.startswith("-") and not tok.startswith("--") and tok != "-v" and len(tok) > 2:
            macro = tok
        else:
            head.append(tok)
    return head + (["--", macro] if macro is not None else [])


def _budget(cmd):
    """Charge one use of `cmd` against RHX_BUDGET; raise Usage when it is used up."""
    spec = os.environ.get("RHX_BUDGET")
    if not spec or cmd not in BUDGET_KINDS:
        return
    limits = {}
    for part in spec.split(","):
        if "=" in part:
            k, v = part.split("=", 1)
            limits[k.strip()] = int(v)
    if cmd not in limits:
        return
    path = os.environ.get("RHX_BUDGET_FILE") or os.path.join(STATE, "budget.json")
    used = _read_json(path) or {}
    if used.get(cmd, 0) >= limits[cmd]:
        raise Usage("`%s` is not available any more in this session (allowed %d time(s), used %d)"
                    % (cmd, limits[cmd], used.get(cmd, 0)))
    used[cmd] = used.get(cmd, 0) + 1
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(used, f)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    args = build_parser().parse_args(_prep_argv(argv))
    try:
        _budget(argv[0] if argv else "")
        return args.fn(args)
    except Usage as e:
        print("=== rhx USAGE ERROR: %s" % e)
        return EXIT_USAGE
    except Infra as e:
        print("=== rhx BRIDGE PROBLEM: %s" % e)
        return EXIT_INFRA
    except KeyboardInterrupt:
        print("interrupted (the job may still be running inside Rhino)")
        return EXIT_INFRA
    except Exception:
        print("=== rhx INTERNAL ERROR (bug in tools/rh.py, not in your model):")
        traceback.print_exc(file=sys.stdout)
        return EXIT_INFRA


if __name__ == "__main__":
    sys.exit(main())
