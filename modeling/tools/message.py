"""Publish a new plaintext team message before sending its path natively."""
import argparse
import datetime
import hashlib
import json
from pathlib import Path
import re
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]


def inside(base, relative):
    if Path(relative).is_absolute():
        raise ValueError('use a workspace-relative path')
    p = (base / relative).resolve()
    if not p.is_relative_to(base.resolve()):
        raise ValueError('path escapes workspace')
    return p


def publish(root, worker, kind, source, reply_to=None, task_id=None, task_revision=None, task_state=None, artifacts=None):
    root = Path(root).resolve()
    runtime = root / 'runtime.json'
    private = runtime.is_file() and json.loads(runtime.read_text(encoding='utf-8')).get('format') == 'worker-runtime-v10'
    if private:
        state = json.loads(runtime.read_text(encoding='utf-8'))
        name = state['worker']
        if worker and worker != name:
            raise ValueError('worker cannot publish for another worker')
        if Path(state['workspace']).resolve() != root or root.parent.name != 'agents' or root.parent.parent.name != 'work':
            raise ValueError('worker workspace identity mismatch')
        base, team, sender = root, root.parents[2], 'worker'
    else:
        if not worker or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,47}', worker):
            raise ValueError('root requires a valid --worker')
        name = worker
        base = inside(root, 'work/agents/' + name)
        state = json.loads((base / 'runtime.json').read_text(encoding='utf-8'))
        if Path(state['workspace']).resolve() != base:
            raise ValueError('worker workspace identity mismatch')
        team, sender = root, 'root'
    draft = inside(root, source)
    content = draft.read_text(encoding='utf-8-sig')
    if not content.strip():
        raise ValueError('empty message')
    reply = None
    if reply_to:
        # Native references are team-relative. Workers may also use their local path.
        q = inside(team if reply_to.replace('\\', '/').startswith('work/agents/') else base, reply_to)
        if not q.is_relative_to(base / 'messages') or q.suffix != '.md':
            raise ValueError('reply must reference this worker message archive')
        prior = json.loads(q.with_suffix('.json').read_text(encoding='utf-8'))
        if hashlib.sha256(q.read_bytes()).hexdigest() != prior['sha256']:
            raise ValueError('referenced message changed')
        reply = q.relative_to(team).as_posix()
    folder = inside(base, 'messages/from_' + sender)
    folder.mkdir(parents=True, exist_ok=True)
    message = folder / ('%020d_%s.md' % (time.time_ns(), uuid.uuid4().hex[:12]))
    raw = content.encode('utf-8')
    if len(raw) > 262144:
        raise ValueError('message exceeds 256 KiB; reference large artifacts by path')
    receipt = dict(format='team-message-v14-1', path=message.relative_to(team).as_posix(),
                   worker=name, sender=sender, kind=kind, reply_to=reply,
                   created_utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),
                   sha256=hashlib.sha256(raw).hexdigest(), bytes=len(raw))
    if task_id is not None:
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,95}', task_id) or type(task_revision) is not int or task_revision < 1:
            raise ValueError('task report requires ID and positive task revision')
        receipt.update(task_id=task_id, task_revision=task_revision, task_state=task_state)
    elif task_revision is not None or task_state is not None:
        raise ValueError('task metadata requires a task ID')
    if task_state is not None and task_state not in ('active', 'waiting', 'blocked', 'ready', 'done'):
        raise ValueError('invalid worker task state')
    declared = []
    for relative in artifacts or []:
        p = inside(root, relative);h = hashlib.sha256()
        with p.open('rb') as f:
            for block in iter(lambda:f.read(1048576), b''):h.update(block)
        declared.append(dict(path=p.relative_to(team).as_posix(), sha256=h.hexdigest()))
    receipt['artifacts'] = declared
    with message.open('xb') as f:
        f.write(raw)
    with message.with_suffix('.json').open('x', encoding='utf-8') as f:
        json.dump(receipt, f, ensure_ascii=False, indent=2)
    return receipt


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--worker')
    p.add_argument('--kind', required=True, choices=['task', 'feedback', 'question', 'result', 'note'])
    p.add_argument('--file', required=True)
    p.add_argument('--reply-to')
    p.add_argument('--task')
    p.add_argument('--task-revision', type=int)
    p.add_argument('--state', choices=['active', 'waiting', 'blocked', 'ready', 'done'])
    p.add_argument('--artifact', action='append', default=[])
    a = p.parse_args()
    receipt = publish(ROOT, a.worker, a.kind, a.file, a.reply_to, a.task, a.task_revision, a.state, a.artifact)
    receipt['native_message'] = 'Read `' + receipt['path'] + '`.'
    print(json.dumps(receipt, ensure_ascii=False))


if __name__ == '__main__':
    main()
