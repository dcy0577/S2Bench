"""Per-worker Python environment, files and Rhino. Cooperative process isolation, not an OS sandbox."""
import argparse
import datetime
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import tempfile

ROOT = Path(__file__).resolve().parents[1]
FLAGS = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0


def local(root, name):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,47}', name):
        raise ValueError('invalid worker name')
    root = Path(root).resolve()
    target = (root / 'work/agents' / name).resolve()
    if target.parent != (root / 'work/agents').resolve() or not target.is_relative_to(root):
        raise ValueError('worker directory escapes team workspace')
    return target


def python_at(base):
    return base / '.pyenv' / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')


def contained(base, relative):
    path = (base / relative).resolve()
    if not path.is_relative_to(base.resolve()):
        raise ValueError('path escapes worker directory')
    return path


def clock(root):
    return json.loads((root / '.s2b_team_clock.json').read_text(encoding='utf-8'))


def manual_name(root):
    return 'CLAUDE.md' if (root / 'CLAUDE.md').is_file() else 'AGENTS.md'


def create(root, name):
    base = local(root, name)
    if time.time() >= clock(root)['stop_at']:
        raise ValueError('team deadline reached')
    base.mkdir(parents=True, exist_ok=False)
    # Separate copies: worker edits cannot change the root tools, inputs or another worker.
    for folder in ('input', 'tools', 'templates', 'models', 'instructions'):
        shutil.copytree(root / folder, base / folder, ignore=shutil.ignore_patterns(
            '__pycache__', '*.pyc', 'worker.py'))
    shutil.copyfile(root / 'TASK.md', base / 'GLOBAL_TASK.md')
    manual = manual_name(root)
    shutil.copyfile(root / manual, base / manual)
    shutil.copyfile(root / '.s2b_team_clock.json', base / '.s2b_team_clock.json')
    if (root / 'team_snapshot.json').exists():
        shutil.copyfile(root / 'team_snapshot.json', base / 'team_snapshot.json')
    for folder in ('output', 'work', '.tmp', 'handoff'):
        (base / folder).mkdir()
    pinned = json.loads((root / '.s2b_worker_runtime.json').read_text())['pinned_python']
    probe = json.loads(subprocess.check_output([pinned, '-I', '-c',
        'import json,sys,sysconfig;print(json.dumps([sys._base_executable,sysconfig.get_path("purelib")]))'], text=True))
    subprocess.run([probe[0], '-I', '-m', 'venv', str(base / '.pyenv')], check=True, creationflags=FLAGS)
    site = Path(subprocess.check_output([str(python_at(base)), '-I', '-c',
        'import sysconfig;print(sysconfig.get_path("purelib"))'], text=True).strip())
    (site / '_s2b_pinned.pth').write_text(probe[1] + '\n', encoding='utf-8')
    state = dict(format='worker-runtime-v10', worker=name, workspace=str(base),
                 python=str(python_at(base)), created=time.time(), status='ready',
                 package_policy='own writable venv over read-only-by-policy pinned dependencies',
                 isolation='separate processes/files/env; shared OS identity, not a security sandbox')
    (base / 'runtime.json').write_text(json.dumps(state, indent=2), encoding='utf-8')
    return state


def environment(base):
    env = dict(os.environ)
    profile = base / '.profile'
    private = [Path(p).resolve() for p in (env.get('USERPROFILE'),env.get('HOME'),env.get('APPDATA'),env.get('LOCALAPPDATA')) if p]
    clean_path = [p for p in env.get('PATH','').split(os.pathsep) if p and not any(Path(p).resolve().is_relative_to(q) for q in private)]
    for key in list(env):
        if key.upper() in {'USERPROFILE','HOME','APPDATA','LOCALAPPDATA','USERNAME','COMPUTERNAME','USERDOMAIN','USERDOMAIN_ROAMINGPROFILE','LOGONSERVER','HOMEDRIVE','HOMEPATH','ONEDRIVE','ONEDRIVECOMMERCIAL','ONEDRIVECONSUMER','PSMODULEPATH'} or key.startswith('S2B_'):
            env.pop(key,None)
    profile.mkdir(parents=True,exist_ok=True)
    env.update(HOME=str(profile),PATH=os.pathsep.join(clean_path))
    for key in ('PYTHONPATH', 'PYTHONHOME', 'RHX_RHINO', 'RHX_BUDGET'):
        env.pop(key, None)
    env.update(PATH=str(python_at(base).parent) + os.pathsep + env.get('PATH', ''),
               VIRTUAL_ENV=str(base / '.pyenv'), TEMP=str(base / '.tmp'), TMP=str(base / '.tmp'),
               PIP_CACHE_DIR=str(base / '.tmp/pip-cache'), PYTHONUSERBASE=str(base / '.tmp/pyuser'),
               PYTHONNOUSERSITE='1', PYTHONUTF8='1', PYTHONIOENCODING='utf-8')
    return env


def refresh_snapshot(root, base, name):
    """Publish the current task and entity revisions before a worker reads them."""
    path = root / "work/team/state.json"
    state = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"tasks": {}, "catalog": {}}
    tasks = []
    for task in state["tasks"].values():
        if task["worker"] == name:
            waiting = [key for key in task["depends_on"] if state["tasks"][key]["status"] != "done"]
            tasks.append(dict(task, waiting_on=waiting))
    catalog = {key: dict(id=key, revision=row["revision"], removed=row["removed"],
                         category=row["value"].get("category"), integration_state=row["integration_state"])
               for key, row in state["catalog"].items()}
    snapshot = dict(generated_at=time.time(), tasks=tasks, catalog=catalog, telemetry_state="unavailable")
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=base, delete=False) as temp:
        json.dump(snapshot, temp)
    os.replace(temp.name, base / "team_snapshot.json")


def command(root, name, kind, args):
    base = local(root, name)
    state = json.loads((base / 'runtime.json').read_text())
    if state['workspace'] != str(base) or state['status'] != 'ready':
        raise ValueError('worker not ready or workspace identity changed')
    remaining = clock(root)['stop_at'] - time.time()
    cleanup = kind == 'rhino' and args and args[0] == 'kill'
    if remaining <= 0 and not cleanup:
        raise ValueError('team deadline reached')
    env = environment(base)
    argv = [str(python_at(base))]
    if kind == 'python':
        argv += args
    else:
        if not args:
            raise ValueError('Rhino command required')
        if args[0] not in {'start','kill','run','exec','shot','info','clear','undo','save','export','status','window','esc','cmd','log'}:
            raise ValueError('unsupported Rhino command')
        if '--rhino' in args or any(a.startswith('--rhino=') for a in args):
            raise ValueError('worker cannot select another Rhino')
        registry = base / '.rhx/state.json'
        rh = json.loads(registry.read_text()) if registry.exists() else {}
        owned = rh.get('started', [])
        root_registry = root / '.rhx/state.json'
        primary = json.loads(root_registry.read_text()).get('default_pid') if root_registry.exists() else None
        if primary and (primary in owned or rh.get('default_pid') == primary):
            raise ValueError('worker registry contains root Rhino')
        if args[0] == 'start':
            args = ['start', '--new'] + [a for a in args[1:] if a != '--new']
            env['RHX_RHINO'] = '0'
        else:
            selected = rh.get('default_pid') or (owned[-1] if cleanup and owned else None)
            if not selected or selected not in owned:
                raise ValueError('start worker Rhino first')
            env['RHX_RHINO'] = str(selected)
        if args[0] in {'save','export'}:
            if len(args) < 2:
                raise ValueError('worker-local output path required')
            contained(base, args[1])
        argv += [str(root / 'tools/worker.py'), '--worker', name, 'bridge'] + args
    # Serialize operations within one worker; distinct workers remain independent.
    lock = base / '.runtime.lock'
    locked = False
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        locked = True
    except FileExistsError:
        if not cleanup:
            raise
    try:
        refresh_snapshot(root, base, name)
        with (base / 'commands.jsonl').open('a', encoding='utf-8') as log:
            log.write(json.dumps(dict(kind=kind, args=args, started=time.time()))+'\n')
        proc = subprocess.Popen(argv, cwd=base, env=env, creationflags=FLAGS,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace')
        try:
            output, _ = proc.communicate(timeout=max(1, remaining) if not cleanup else 120)
            (base / 'last_command.log').write_text(output, encoding='utf-8')
            print(output, end='', flush=True)
            return proc.returncode
        except subprocess.TimeoutExpired:
            if os.name == 'nt':
                subprocess.run(['taskkill', '/T', '/F', '/PID', str(proc.pid)], capture_output=True, creationflags=FLAGS)
            else:
                proc.kill()
            proc.wait()
            raise
    finally:
        if locked:
            lock.unlink(missing_ok=True)


def bridge_command(root, name, args):
    """Runs inside the worker's own Python process; register even failed Rhino startups."""
    base = local(root, name)
    spec = importlib.util.spec_from_file_location('private_rhino_bridge', base / 'tools/rh.py')
    bridge = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bridge)
    parsed = bridge.build_parser().parse_args(bridge._prep_argv(args))
    original = bridge.subprocess
    native_list, native_processes = bridge.list_instances, bridge.rhino_processes
    def registered():
        return {int(p) for p in bridge._state().get('started', [])}
    bridge.list_instances = lambda: [i for i in native_list() if i[0] in registered()]
    bridge.rhino_processes = lambda: [p for p in native_processes() if p in registered()]
    if parsed.cmd == 'start':
        if any(bridge.pid_alive(pid) for pid in registered()):
            raise ValueError('worker already has a live Rhino; reuse it or kill it first')
        class LaunchProxy:
            def __getattr__(self, key):
                return getattr(original, key)
            def Popen(self, *a, **kw):
                if os.name == 'nt':
                    kw['creationflags'] = kw.get('creationflags', 0) | FLAGS
                process = original.Popen(*a, **kw)
                state = bridge._state()
                state['started'] = sorted(set(state.get('started', [])) | {process.pid})
                state['default_pid'] = process.pid
                bridge._save_state(state)
                return process
        bridge.subprocess = LaunchProxy()
    return parsed.fn(parsed)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--worker', required=True)
    p.add_argument('command', choices=['create','python','rhino','bridge'])
    p.add_argument('args', nargs=argparse.REMAINDER)
    args = p.parse_args()
    if args.command == 'bridge':
        if Path(sys.prefix).resolve() != (local(ROOT, args.worker) / '.pyenv').resolve():
            raise ValueError('internal bridge requires the private worker interpreter')
        return bridge_command(ROOT, args.worker, args.args)
    if args.command == 'create':
        if args.args:
            p.error('create takes no extra arguments')
        state = create(ROOT, args.worker)
        deadline = clock(ROOT)['stop_at']
        deadline_utc = datetime.datetime.fromtimestamp(deadline, datetime.timezone.utc).isoformat()
        print(json.dumps(dict(worker=args.worker, workspace=local(ROOT,args.worker).relative_to(ROOT).as_posix(),
            python=Path(state['python']).relative_to(local(ROOT,args.worker)).as_posix(), handoff='handoff/', status='ready',
            team_deadline_utc=deadline_utc, remaining_s=max(0, round(deadline-time.time(), 1)),
            worker_guidance=('Your working directory is `'+local(ROOT,args.worker).relative_to(ROOT).as_posix()+'/`. '
                'Before using the toolkit, read `'+(local(ROOT,args.worker)/manual_name(ROOT)).relative_to(ROOT).as_posix()+'`. '
                'For the global scene task background, consult `'+local(ROOT,args.worker).relative_to(ROOT).as_posix()+'/GLOBAL_TASK.md`. '
                'GLOBAL_TASK.md is background, not your assigned subtask; the coordinator owns final integration and submission. '
                'Read the published assignment file for your specific scope and deliverables, and complete only that assigned subtask. '
                'The team shares one 45-minute budget; its deadline is '+deadline_utc+'. '
                'You have only the remaining team time. Query `python tools/worker.py --worker '+args.worker+' python tools/team.py status` for refreshed state. '
                'Before each substantive reply, publish a UTF-8 draft '
                'with `python tools/worker.py --worker '+args.worker+' python tools/message.py '
                '--kind result --file work/DRAFT.md --reply-to RECEIVED_PATH --task TASK_ID --task-revision N --state ready`, '
                'then send a direction to read its returned path using native messaging. '
                'Use kind question or feedback as needed; preserve published files.'))))
        return 0
    return command(ROOT, args.worker, args.command, args.args)


if __name__ == '__main__':
    sys.exit(main())
