"""Unit denominators and missing-role policy for the paper."""
from statistics import mean


def cell_from_result(result):
    """Per-rule cell values from one contract result."""
    cells = {}
    for m in result['rule_metrics']:
        t = m['test_id']
        p, f, b, i = m['PASS'], m['FAIL'], m.get('blocked_units', 0), m.get('unresolved_diagnostic_count', 0)
        state = m['execution_state']
        info = dict(PASS=p, FAIL=f, BLOCKED=b, UNRESOLVED=i, execution_state=state, applicability=m['applicability'])
        if state == 'NOT_SELECTED':
            info.update(q=None, flag='not_selected')
        elif state == 'ERROR':
            info.update(q=0.0, flag='rule_execution_error')
        elif m.get('unit_cohorts'):
            # Separate normalisation per operational unit cohort, equal weights.
            qs = []
            recs = [r for r in result['records'] if r['test_id'] == t]
            for c in m['unit_cohorts']:
                sub = [r for r in recs if r['unit_kind'] == c['unit_kind']
                       and r.get('measurements', {}).get('mode', r['mode']) == c['mode']]
                cb = sum(r['execution_state'] == 'BLOCKED_BY_INPUT' for r in sub)
                ci = sum(r['execution_state'] == 'INCOMPLETE' for r in sub)
                den = c['PASS'] + c['FAIL'] + cb + ci
                if den:
                    qs.append(c['PASS'] / den)
            info.update(q=mean(qs) if qs else 0.0, flag='unit_cohorts' if qs else 'empty_scope',
                        unit_cohorts=len(qs))
        else:
            den = p + f + b + i
            info.update(q=p / den if den else 0.0, flag='measured' if den else 'empty_scope')
        info['valid_complete'] = state == 'COMPLETE' and (p + f) > 0 and not b and not i
        cells[t] = info
    # A required task role that is absent (failed role-presence obligation) zeroes the cells of the
    # required rules whose eligible roles include it: the "affected score cells" of the paper.
    rules = result['effective_configuration']['rules']
    missing = set()
    for o in result.get('coverage_obligations', []):
        if o['id'].startswith('required_task_role:') and o['status'] == 'FAIL':
            missing.add(o['id'].split(':', 1)[1])
    for t, info in cells.items():
        affected = missing & set(rules[t]['selector'].get('roles') or [])
        if affected and info['applicability'] == 'required' and info['q'] is not None:
            info.update(q_measured=info['q'], q=0.0, flag='missing_required_role', missing_roles=sorted(affected))
    return cells
