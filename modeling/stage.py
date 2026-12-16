"""Stage a standalone agent workspace from the two permitted scene inputs."""
import argparse
import json
from pathlib import Path
import shutil
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
TEAM_TOOLS = {"team.py", "message.py", "worker.py"}


def write_instructions(workspace, name, manual):
    text = (HERE / name).read_text(encoding="utf-8")
    (workspace / name).write_text(text.replace("AGENTS.md", manual), encoding="utf-8")


def stage(scene, target, team, harness="codex"):
    manual = {"codex": "AGENTS.md", "pi": "AGENTS.md", "claude": "CLAUDE.md"}[harness]
    inputs = scene.resolve() / "input"
    target = target.resolve()
    if target.exists():
        raise ValueError("Choose a new workspace directory")
    if target.is_relative_to(scene.resolve()) or target.is_relative_to(HERE):
        raise ValueError("Choose a workspace outside the scene and the toolkit")
    files = [inputs / name for name in ("cloud.laz", "classes.json")]
    if not all(p.is_file() for p in files):
        raise ValueError("The prepared scene needs input/cloud.laz and input/classes.json")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as temp:
        work = Path(temp) / "workspace"
        for folder in ("input", "work", "output"):
            (work / folder).mkdir(parents=True)
        for path in files:
            shutil.copyfile(path, work / "input" / path.name)
        excluded = ["__pycache__", "*.pyc"]
        if not team:
            excluded.extend(TEAM_TOOLS)
        for folder in ("tools", "templates", "models", "tests"):
            shutil.copytree(HERE / folder, work / folder, ignore=shutil.ignore_patterns(*excluded))
        shutil.copyfile(HERE / "MANUAL.md", work / manual)
        write_instructions(work, "TASK.md", manual)
        if team:
            shutil.copytree(HERE / "instructions", work / "instructions")
            write_instructions(work, "COORDINATOR.md", manual)
            write_instructions(work, "instructions/common.md", manual)
            now = time.time()
            settings = {".s2b_worker_runtime.json": {"pinned_python": sys.executable},
                        ".s2b_team_clock.json": {"start_utc": now, "stop_at": now + 2700, "budget_s": 2700}}
            for name, data in settings.items():
                (work / name).write_text(json.dumps(data), encoding="utf-8")
        work.rename(target)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scene", required=True, type=Path, help="prepared scene directory")
    parser.add_argument("--out", required=True, type=Path, help="new agent workspace")
    parser.add_argument("--team", action="store_true", help="include the coordinator and worker tools")
    parser.add_argument("--harness", choices=("codex", "claude", "pi"), default="codex",
                        help="use the instruction filename read by the selected harness")
    args = parser.parse_args()
    stage(args.scene, args.out, args.team, args.harness)


if __name__ == "__main__":
    main()
