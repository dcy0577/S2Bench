"""Evaluate one submission against a public scene's frozen engineering contract."""
import argparse
import csv
import difflib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys

BENCHMARK = Path(__file__).resolve().parents[1] / "benchmark"
MAX_TRIANGLES = 2_500_000
EDITION = "s2bench-engineering-v1"
LISTED_COMPONENTS = 5


class UsageError(ValueError):
    """A problem with the command or the environment. The command reports it without a traceback."""


def require_checker():
    """Load the compiled checker, or explain which interpreter it needs."""
    try:
        import model_checker  # noqa: F401
    except ImportError as exc:
        if getattr(exc, "name", None) not in (None, "model_checker"):
            raise
        found = (f"{platform.python_implementation()} {platform.python_version()} on "
                 f"{platform.system()} {platform.machine()}")
        raise UsageError(
            "The compiled engineering checker (evaluation/model_checker.*) could not be loaded. "
            "It supports CPython 3.10 on 64-bit Windows and 64-bit Linux. "
            f"This interpreter is {found}. ({exc})") from None


def unknown_scene(scene, index):
    message = f"Unknown scene '{scene}'. --scene takes a <dataset>/<scene> ID from benchmark/scenes.csv."
    parts = [p for p in str(scene).replace("\\", "/").split("/") if p]
    tail = "/".join(parts[-2:])
    if tail in index and tail != scene:
        return f"{message} Use '{tail}', the ID, and not the scene directory path."
    close = difflib.get_close_matches(tail, index, n=3, cutoff=0.6)
    if not close:
        same_name = [s for s in index if parts and s.split("/")[1].lower() == parts[-1].lower()]
        close = same_name[:3]
    if close:
        message += " Did you mean " + " or ".join(f"'{s}'" for s in close) + "?"
    return message


def load_protocol(scene):
    """Return the digest of the scene's frozen contract and the paper rules that apply to it.

    The contracts are part of the compiled checker. The public index pins the digest of each one.
    """
    require_checker()
    from model_checker.contracts.bundled import identity
    with (BENCHMARK / "scenes.csv").open(encoding="utf-8", newline="") as stream:
        index = {r["scene"]: r for r in csv.DictReader(stream)}
    if scene not in index:
        raise UsageError(unknown_scene(scene, index))
    found = identity(scene)
    if (found["sha256"] != index[scene]["contract_sha256"] or found["scene_id"] != scene
            or found["dataset"] != scene.split("/")[0] or found["geometry_source"] != "delivered"):
        raise UsageError(
            f"The contract of '{scene}' inside the compiled checker does not match benchmark/scenes.csv. "
            "Use the checker and the index from the same release.")
    return found["sha256"], index[scene]["paper_rules"].split()


def listed(ids):
    ids = list(dict.fromkeys(ids))
    text = ", ".join(ids[:LISTED_COMPONENTS])
    more = len(ids) - LISTED_COMPONENTS
    return f"{len(ids)} component{'s' if len(ids) != 1 else ''}: {text}" + (f" and {more} more" if more > 0 else "")


def failure_reasons(result):
    """Name what keeps a scored model from passing: the delivery, the required coverage, the rules, the run."""
    if result["model_conformance"] == "PASS":
        return []
    reasons, by_component = [], {}
    for failure in result["input_failures"]:
        label = failure["reason"]
        qualifier = failure.get("rule") or failure.get("mode") or failure.get("format") or failure.get("declared")
        if qualifier:
            label += f" ({qualifier})"
        if failure.get("object_id"):
            by_component.setdefault(label, []).append(failure["object_id"])
        else:
            reasons.append(f"input: {label}" + (f": {failure['detail']}" if failure.get("detail") else ""))
    reasons += [f"input: {label}: {listed(ids)}" for label, ids in by_component.items()]
    for obligation in result["coverage_obligations"]:
        if obligation["status"] != "FAIL":
            continue
        kind, _, name = obligation["id"].partition(":")
        if kind == "required_task_role":
            reasons.append(f"coverage: required role '{name}' is missing from the task region")
        elif kind == "required_units":
            reasons.append(f"coverage: required rule {name} has no applicable unit")
        else:
            reasons.append(f"coverage: {obligation['id']}: {obligation['reason']}")
    for metric in result["rule_metrics"]:
        if metric["FAIL"]:
            units = (metric["PASS"] + metric["FAIL"] + metric.get("blocked_units", 0)
                     + metric.get("unresolved_diagnostic_count", 0))
            reasons.append(f"rule {metric['test_id']}: {metric['FAIL']} of {units} units failed")
    for error in result["errors"]:
        rules = ", ".join(error.get("tests", [])) or "checker"
        reasons.append(f"execution: {rules}: {error.get('error', 'error')}: {error.get('detail', '')}".rstrip(": "))
    unresolved = result.get("unresolved_numerical_units", 0)
    if unresolved:
        reasons.append(f"execution: {unresolved} unit{'s' if unresolved != 1 else ''} could not be decided")
    return reasons


def unscored(info, paper_rules, state, reason, **details):
    rules = {rule: dict(PASS=None, FAIL=None, BLOCKED=None, UNRESOLVED=None, q=0.0, flag=state.lower())
             for rule in paper_rules}
    return dict(**info, state=state, engineering_pass=False, input_conformance=None, coverage_conformance=None,
                reasons=[reason], rules=rules, **details)


def evaluate(scene, submission):
    digest, paper_rules = load_protocol(scene)
    from model_checker.contracts.bundled import score
    from model_checker.contracts.inputs import input_files
    from model_checker.geometry_validity.source import load_views
    from scan2bim_eval.submission import SubmissionError
    from model_checker.contracts.schema import ContractError

    info = dict(scene=scene, contract_sha256=digest)
    try:
        before = input_files(submission)
        views = load_views(submission, prefer_native=False)
    except (ContractError, SubmissionError, FileNotFoundError, json.JSONDecodeError) as exc:
        return unscored(info, paper_rules, "INVALID_SUBMISSION", f"submission: {exc}")
    triangles = sum(len(c.F) for c in views["active"])
    if not triangles:
        return unscored(info, paper_rules, "INVALID_SUBMISSION", "submission: the model has no triangles",
                        triangles=0)
    if triangles > MAX_TRIANGLES:
        return unscored(info, paper_rules, "EXECUTION_LIMIT",
                        f"limit: {triangles} triangles exceed the limit of {MAX_TRIANGLES}", triangles=triangles)
    result = score(scene, views, {"edition": EDITION, "distribution": "public-subset"})
    if input_files(submission) != before:
        raise RuntimeError("Submission changed during scoring")
    from rule_scores import cell_from_result
    cells = cell_from_result(result)
    rows = {}
    for rule in paper_rules:
        cell = cells[rule]
        rows[rule] = {field: cell[field] for field in ("PASS", "FAIL", "BLOCKED", "UNRESOLVED", "q", "flag")}
    state = result["model_conformance"]
    return dict(**info, state=state, engineering_pass=state == "PASS",
                input_conformance=result["input_conformance"], coverage_conformance=result["coverage_conformance"],
                reasons=failure_reasons(result), rules=rows)


def run(args):
    if args.worker:
        print(json.dumps(evaluate(args.scene, args.submission), indent=2, allow_nan=False))
        return 0
    digest, rules = load_protocol(args.scene)
    from model_checker.contracts.resources import SCORING_WATCHDOG_SECONDS
    env = dict(os.environ)
    env.setdefault("OMP_NUM_THREADS", "4")
    env.setdefault("OPENBLAS_NUM_THREADS", "1")
    command = [sys.executable, "-B", __file__, "--worker", "--scene", args.scene,
               "--submission", str(args.submission)]
    try:
        completed = subprocess.run(command, timeout=SCORING_WATCHDOG_SECONDS, env=env)
        return completed.returncode
    except subprocess.TimeoutExpired:
        info = dict(scene=args.scene, contract_sha256=digest)
        result = unscored(info, rules, "EXECUTION_LIMIT",
                          f"limit: the check exceeded {SCORING_WATCHDOG_SECONDS} seconds",
                          time_limit_seconds=SCORING_WATCHDOG_SECONDS)
        print(json.dumps(result, indent=2, allow_nan=False))
        return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scene", required=True, help="dataset/scene from benchmark/scenes.csv")
    parser.add_argument("--submission", required=True, type=Path)
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    try:
        return run(args)
    except UsageError as exc:
        print(f"engineering.py: error: {exc}", file=sys.stderr)
    except ModuleNotFoundError as exc:
        print(f"engineering.py: error: The Python package '{exc.name}' is missing. Install the pinned "
              "requirements with: python -m pip install -r requirements.txt", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
