"""Read the checked-out canonical telecom RL splits without importing tau2."""
import hashlib
import json
import re
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / 'tau2-bench/data/tau2/domains/telecom'
ISSUES = {'mobile_data_issue': 'Mobile data', 'service_issue': 'Service connectivity', 'mms_issue': 'MMS messaging'}


def read_json(path):
    return json.loads(path.read_text())


def classification(task_id):
    match = re.fullmatch(r'\[([^]]+)\](.*?)\[PERSONA:(.*?)\]', task_id)
    if not match:
        raise ValueError(f'Unrecognized telecom classification: {task_id}')
    issue, faults, persona = match.groups()
    return {'issue': issue, 'issue_label': ISSUES[issue], 'faults': faults.split('|'), 'persona': persona}


class Benchmark:
    def __init__(self):
        self.tasks = {t['id']: t for t in read_json(DATA / 'tasks.json')}
        self.splits = read_json(DATA / 'split_tasks.json')
        self.digest = hashlib.sha256((DATA / 'tasks.json').read_bytes() + (DATA / 'split_tasks.json').read_bytes()).hexdigest()

    def task(self, task_id):
        task = self.tasks[task_id]
        return {**task, **classification(task_id), 'splits': [k for k in ('test', 'train') if task_id in self.splits[k]]}

    def catalog(self):
        tasks = [self.task(i) for s in ('test', 'train') for i in self.splits[s]]
        faults = Counter(f for t in self.tasks for f in classification(t)['faults'])
        return {'name': 'τ²-bench', 'domain': 'telecom', 'sha256': self.digest,
                'counts': {k: len(v) for k, v in self.splits.items()},
                'issues': [{'id': k, 'name': v} for k, v in ISSUES.items()],
                'faults': [{'id': k, 'name': k.replace('_', ' ').capitalize(), 'full_count': v} for k, v in sorted(faults.items())],
                'tasks': [{k: t[k] for k in ('id', 'issue', 'issue_label', 'faults', 'persona', 'splits', 'ticket')} for t in tasks]}


PROPERTY_DATA_FILES = ('tasks.json', 'db.json', 'policy.md', 'split_tasks.json')
PROPERTY_RUNTIME_FILES = ('environment.py', 'tools.py', 'data_model.py', 'utils.py')


class PropertyBenchmark:
    """Property maintenance evaluation pairs share a seed DB and policy."""
    def __init__(self):
        directory = ROOT / 'property_management'
        self.tasks = {task['id']: task for task in read_json(directory / 'tasks.json')}
        self.splits = read_json(directory / 'split_tasks.json')
        digest = hashlib.sha256()
        for name in PROPERTY_DATA_FILES + PROPERTY_RUNTIME_FILES:
            digest.update(hashlib.sha256((directory / name).read_bytes()).digest())
        self.digest = digest.hexdigest()


def reference_status(call, actions):
    """Diagnostic only: absence from a minimal reference is NOT an incorrect call."""
    candidates = [a for a in actions if a['name'] == call['name'] and a.get('requestor', 'assistant') == call['requestor']]
    for action in candidates:
        keys = action.get('compare_args')
        if keys is None:
            keys = set(action['arguments']) | set(call['arguments'])
        if all(k in call['arguments'] and k in action['arguments'] and call['arguments'][k] == action['arguments'][k] for k in keys):
            return 'reference_match'
    return 'argument_mismatch' if candidates else 'unscored'


def summarize(results):
    completed = [r for r in results if r.get('simulation')]
    passed = sum(r['simulation']['reward_info']['reward'] == 1 for r in completed)
    generations = [e for r in results for e in r.get('events', []) if e['kind'] == 'generation' and e['role'] == 'assistant' and e.get('completion_tokens') is not None and not e.get('error')]
    seconds = sum(e['duration_seconds'] for e in generations)
    tokens = sum(e['completion_tokens'] for e in generations)
    return {'completed': len(completed), 'errors': len(results) - len(completed), 'passed': passed,
            'success_rate': passed / len(completed) if completed else None,
            'completion_tokens': tokens, 'generation_seconds': seconds,
            'tokens_per_second': tokens / seconds if seconds else None,
            'tool_calls': sum(e['kind'] == 'tool' for r in results for e in r.get('events', []))}
