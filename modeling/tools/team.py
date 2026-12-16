"""Task-independent team state and root-owned acceptance of versioned proposals."""
import argparse
from contextlib import contextmanager
import copy
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]


def read(p):
    return json.loads(p.read_text(encoding='utf-8'))


def utc():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def inside(root, value):
    if Path(value).is_absolute():
        raise ValueError('relative path required')
    p = (root / value).resolve()
    if not p.is_relative_to(root.resolve()):
        raise ValueError('path escapes workspace')
    return p


def digest(p):
    h = hashlib.sha256()
    with p.open('rb') as f:
        for block in iter(lambda: f.read(1048576), b''):
            h.update(block)
    return h.hexdigest()


def identity(root):
    root = Path(root).resolve()
    if (root / 'runtime.json').is_file():
        s = read(root / 'runtime.json')
        if s.get('format') == 'worker-runtime-v10':
            if Path(s['workspace']).resolve() != root or root.parent.name != 'agents' or root.parent.parent.name != 'work':
                raise ValueError('worker identity mismatch')
            return root.parents[2], s['worker']
    return root, 'root'


def coordinator(root):
    if identity(root)[1] != 'root':
        raise ValueError('only coordinator may mutate tasks or accepted catalog')


def valid_id(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,95}', value):
        raise ValueError('invalid stable identifier')
    return value


def state(root):
    p = root / 'work/team/state.json'
    return read(p) if p.exists() else dict(format='team-state-v15-1', tasks={}, catalog={}, history=[])


@contextmanager
def transaction(root):
    coordinator(root)
    folder = root / 'work/team';folder.mkdir(parents=True, exist_ok=True)
    lock = folder / '.lock'
    with lock.open('x'):
        pass
    try:
        s = state(root)
        yield s
        p = folder / ('state.' + uuid.uuid4().hex + '.tmp')
        p.write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding='utf-8')
        os.replace(p, folder / 'state.json')
    finally:
        lock.unlink(missing_ok=True)


def clock(root, now=None):
    p = root / '.s2b_team_clock.json'
    if not p.exists():
        return dict(state='unavailable', remaining_s=None, deadline_utc=None)
    c = read(p);stop = c['stop_at'];now = time.time() if now is None else now
    return dict(state='expired' if now >= stop else 'running', remaining_s=max(0, round(stop-now, 1)),
                deadline_utc=datetime.datetime.fromtimestamp(stop, datetime.timezone.utc).isoformat(),
                budget_s=c.get('budget_s'), start_utc=c.get('start_utc'))


def cached_digest(p, cache):
    st = p.stat();key = (str(p), st.st_size, st.st_mtime_ns)
    if key not in cache:cache[key] = digest(p)
    return cache[key]


def bind(root, paths, hashes=None):
    team, _ = identity(root)
    hashes = {} if hashes is None else hashes
    if not isinstance(paths, list):
        raise ValueError('artifact paths must be a list')
    return [dict(path=inside(root, p).relative_to(team).as_posix(), sha256=cached_digest(inside(root, p), hashes)) for p in paths]


def task(root, order):
    root = Path(root).resolve();coordinator(root)
    name = valid_id(order['id']);worker = valid_id(order['worker'])
    body = inside(root, order['message']);receipt = read(body.with_suffix('.json'))
    base = inside(root, 'work/agents/' + worker)
    if not body.is_relative_to(base / 'messages/from_root') or receipt['sender'] != 'root' or receipt['worker'] != worker or digest(body) != receipt['sha256']:
        raise ValueError('assignment must be a published root message for this worker')
    status = order.get('status', 'assigned')
    if type(order.get('independent_review', False)) is not bool:
        raise ValueError('independent_review must be boolean')
    if not isinstance(order.get('kind', 'general'), str):
        raise ValueError('task kind must be a free-form string')
    if status not in ('assigned', 'waiting', 'cancelled', 'done'):
        raise ValueError('invalid coordinator task status')
    deps = order.get('depends_on', [])
    with transaction(root) as s:
        old = s['tasks'].get(name)
        revision = old['revision'] if old else 0
        if type(order.get('expected_revision', 0)) is not int or order.get('expected_revision', 0) != revision:
            raise ValueError('stale task revision')
        if not isinstance(deps, list) or any(d == name or d not in s['tasks'] for d in deps):
            raise ValueError('unknown or self task dependency')
        # Reassignment may change edges; reject cycles before committing.
        graph = {k:v.get('depends_on', []) for k,v in s['tasks'].items()};graph[name] = deps
        def visit(k, stack):
            if k in stack:
                raise ValueError('cyclic task dependency')
            for d in graph[k]:visit(d, stack | {k})
        visit(name, set())
        row = dict(id=name, worker=worker, revision=revision+1, status=status,
                   kind=order.get('kind', 'general'), independent_review=order.get('independent_review', False),
                   depends_on=deps, message=body.relative_to(root).as_posix(), message_sha256=receipt['sha256'], updated_utc=utc())
        s['tasks'][name] = row;s['history'].append(dict(event='task', before=old, after=row))
    return dict(task=row, budget=clock(root), native_message='Read `'+row['message']+'`. Task '+name+' revision '+str(row['revision'])+'.')


def propose(root, draft):
    root = Path(root).resolve();team, sender = identity(root)
    changes = copy.deepcopy(draft['changes'])
    if not changes or not isinstance(changes, list):
        raise ValueError('nonempty changes list required')
    seen = set();proposal_id = uuid.uuid4().hex;hashes = {}
    folder = root / 'work/proposals' / proposal_id
    for c in changes:
        name = valid_id(c['id'])
        if name in seen or type(c['base_revision']) is not int or c['base_revision'] < 0:
            raise ValueError('duplicate entity or invalid base revision')
        seen.add(name)
        if c.get('operation', 'upsert') not in ('upsert', 'remove'):
            raise ValueError('invalid operation')
        value = c.get('value', {})
        if not isinstance(value, dict) or not isinstance(value.get('evidence', []), list) or not isinstance(value.get('unresolved', []), list):
            raise ValueError('value requires evidence and unresolved lists')
        if value.get('category') is not None and not isinstance(value['category'], str):
            raise ValueError('category must be a string or null')
        value.setdefault('category', None);value.setdefault('evidence', []);value.setdefault('unresolved', [])
        bound = bind(root, value.get('artifacts', []), hashes)
        for a in bound:
            source = inside(team, a['path']);destination = folder / 'artifacts' / (a['sha256'] + source.suffix)
            destination.parent.mkdir(parents=True, exist_ok=True)
            if not destination.exists():shutil.copyfile(source, destination)
            if cached_digest(destination, hashes) != a['sha256']:raise ValueError('artifact changed during proposal snapshot')
            a['source_path'] = a['path'];a['path'] = destination.relative_to(team).as_posix()
        value['artifacts'] = bound;c['value'] = value
    folder.mkdir(parents=True, exist_ok=True)
    p = folder / 'proposal.json'
    record = dict(format='team-proposal-v15-1', sender=sender, created_utc=utc(), changes=changes)
    with p.open('x', encoding='utf-8') as f:json.dump(record, f, ensure_ascii=False, indent=2)
    return dict(path=p.relative_to(team).as_posix(), sha256=digest(p), entities=sorted(seen), accepted=False)


def accept(root, relative, expected_sha256):
    root = Path(root).resolve();coordinator(root);p = inside(root, relative)
    if digest(p) != expected_sha256:
        raise ValueError('proposal changed since handoff')
    d = read(p)
    if d['format'] != 'team-proposal-v15-1':raise ValueError('unknown proposal format')
    sender = d['sender'];base = root if sender == 'root' else inside(root, 'work/agents/' + valid_id(sender))
    if not p.is_relative_to(base / 'work/proposals'):raise ValueError('proposal origin mismatch')
    # All changes commit together, only after every revision and artifact is checked.
    with transaction(root) as s:
        changes = copy.deepcopy(d['changes']);seen = set();hashes = {}
        for c in changes:
            name = valid_id(c['id']);old = s['catalog'].get(name);revision = old['revision'] if old else 0
            if name in seen or type(c['base_revision']) is not int or c['base_revision'] != revision:
                raise ValueError('stale or duplicate entity revision: ' + name)
            seen.add(name)
            if c.get('operation', 'upsert') not in ('upsert', 'remove'):raise ValueError('invalid operation')
            for a in c['value']['artifacts']:
                artifact = inside(root, a['path'])
                if not artifact.is_relative_to(base) or cached_digest(artifact, hashes) != a['sha256']:
                    raise ValueError('proposal artifact changed or escapes author workspace')
        for c in changes:
            name = c['id'];old = s['catalog'].get(name)
            row = dict(id=name, revision=c['base_revision']+1, removed=c.get('operation') == 'remove',
                       value=c['value'], source=dict(author=sender, proposal=relative, sha256=expected_sha256),
                       integration_state='selected', updated_utc=utc())
            s['catalog'][name] = row;s['history'].append(dict(event='accept', before=old, after=row))
    return dict(accepted=sorted(seen), integration_state='selected', model_modified=False)


def integrated(root, manifest):
    root = Path(root).resolve();coordinator(root)
    artifacts = bind(root, manifest['artifacts'])
    if not artifacts:raise ValueError('root integration artifacts required')
    with transaction(root) as s:
        for e in manifest['entities']:
            row = s['catalog'][e['id']]
            if row['revision'] != e['revision']:raise ValueError('stale integration revision')
        for e in manifest['entities']:
            row = s['catalog'][e['id']]
            before = copy.deepcopy(row);row.update(integration_state='declared_integrated', integration_artifacts=artifacts)
            s['history'].append(dict(event='integrate', before=before, after=copy.deepcopy(row), at_utc=utc()))
    return dict(state='declared_integrated', qualification='Root declaration with artifact hashes; not proof of geometric equivalence.')


def view(root):
    root = Path(root).resolve();team, sender = identity(root)
    p = root / 'team_snapshot.json'
    live = read(p) if p.exists() else dict(telemetry_state='unavailable', native_workers=[], usage=None)
    if sender != 'root':
        entries = live.get('catalog', {})
        live['catalog'] = dict(entities=len(entries),
            selected=sum(r.get('integration_state') == 'selected' for r in entries.values()),
            declared_integrated=sum(r.get('integration_state') == 'declared_integrated' for r in entries.values()))
    live['budget'] = clock(root)
    live['snapshot_age_s'] = max(0, time.time()-live['generated_at']) if 'generated_at' in live else None
    if sender == 'root':
        s = state(root);live['tasks'] = list(s['tasks'].values())
        live['catalog'] = dict(entities=len(s['catalog']),
            selected=sum(r['integration_state'] == 'selected' for r in s['catalog'].values()),
            declared_integrated=sum(r['integration_state'] == 'declared_integrated' for r in s['catalog'].values()))
        reports = [];report_errors = []
        for m in sorted(root.glob('work/agents/*/messages/from_worker/*.json')):
            try:
                d = read(m);body = m.with_suffix('.md')
                if digest(body) != d['sha256']:raise ValueError('message changed')
                if d.get('task_id'):reports.append(d)
            except (OSError, ValueError, KeyError, TypeError):
                report_errors.append(m.relative_to(root).as_posix())
        for t in live['tasks']:
            matches = [d for d in reports if d['task_id'] == t['id'] and d.get('task_revision') == t['revision'] and d['worker'] == t['worker']]
            t['worker_report'] = max(matches, key=lambda d:d['created_utc']) if matches else None
            if t['worker_report']:
                report = t['worker_report'];base = inside(root, 'work/agents/' + t['worker'])
                intact = True
                for a in report.get('artifacts', []):
                    try:
                        artifact = inside(root, a['path'])
                        intact &= artifact.is_relative_to(base) and digest(artifact) == a['sha256']
                    except (OSError, ValueError, KeyError):intact = False
                t['reported_artifacts_intact'] = bool(intact)
            t['waiting_on'] = [i for i in t['depends_on'] if s['tasks'][i]['status'] != 'done']
        live['qualification'] = 'Native activity and worker reports are separate. Read artifacts before treating a handoff as usable.'
        live['invalid_reports'] = report_errors
    return live


def catalog(root, entity=None, offset=0, limit=20):
    root = Path(root).resolve();_, sender = identity(root)
    if sender == 'root':entries = state(root)['catalog']
    else:entries = read(root / 'team_snapshot.json').get('catalog', {})
    if entity is not None:return entries[valid_id(entity)]
    if offset < 0 or not 1 <= limit <= 100:raise ValueError('invalid catalog page')
    names = sorted(entries)
    return dict(total=len(names), offset=offset, entries=[{k:v for k,v in entries[n].items()
        if k in ('id', 'revision', 'removed', 'integration_state')} for n in names[offset:offset+limit]])


def main():
    p = argparse.ArgumentParser(description=__doc__);p.add_argument('command', choices=['status', 'catalog', 'task', 'propose', 'accept', 'integrated'])
    p.add_argument('--file');p.add_argument('--proposal');p.add_argument('--sha256')
    p.add_argument('--id');p.add_argument('--offset', type=int, default=0);p.add_argument('--limit', type=int, default=20)
    a = p.parse_args()
    if a.command == 'status':out = view(ROOT)
    elif a.command == 'catalog':out = catalog(ROOT, a.id, a.offset, a.limit)
    elif a.command == 'task':out = task(ROOT, read(inside(ROOT, a.file)))
    elif a.command == 'propose':out = propose(ROOT, read(inside(ROOT, a.file)))
    elif a.command == 'accept':out = accept(ROOT, a.proposal, a.sha256)
    else:out = integrated(ROOT, read(inside(ROOT, a.file)))
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == '__main__':main()
