"""Durable local jobs, RunPod v2 provisioning, and bounded GPU lifecycle."""
import json
import os
import secrets
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from dashboard.benchmark import ROOT, Benchmark, PropertyBenchmark, read_json, summarize
from dashboard.worker import atomic_json, safe_error
from dashboard.simulators import DEFAULT_USER_MODEL, USER_MODELS, simulator_args

MODEL = 'google/gemma-4-E4B-it'
# Pinned so repeated runs use the same serving stack; 0.34.0 is the verified Gemma 4 tool-calling version.
DEFAULT_VLLM_IMAGE = 'vllm/vllm-openai:v0.34.0'
ACTIVE = {'queued', 'provisioning', 'warming', 'running', 'cancelling', 'cleaning'}
GPU_TYPES = ['NVIDIA RTX A6000', 'NVIDIA A40', 'NVIDIA RTX 6000 Ada Generation',
             'NVIDIA L40S', 'NVIDIA A100 80GB PCIe']


def load_env():
    """Read a simple KEY=value .env without executing shell expressions."""
    env = dict(os.environ)
    file = ROOT / '.env'
    if file.exists():
        for line in file.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            key, value = line.split('=', 1)
            env.setdefault(key.strip(), value.strip().strip('"\''))
    return env


class ProviderError(RuntimeError):
    """Sanitized provider rejection safe to show in the dashboard."""
    def __init__(self, status, message):
        self.status = status
        super().__init__(message)


def request_json(url, key, method='GET', payload=None, timeout=30):
    request = Request(url, data=json.dumps(payload).encode() if payload is not None else None,
                      headers={'Authorization': f'Bearer {key}', 'Content-Type': 'application/json'}, method=method)
    try:
        with urlopen(request, timeout=timeout) as response:
            raw = response.read()
            return json.loads(raw) if raw else {}
    except HTTPError as exc:
        if method == 'DELETE' and exc.code == 404:
            return {}
        # Retain useful validation errors, but redact all submitted credentials.
        detail = ''
        try:
            error = json.loads(exc.read(16384))
            detail = json.dumps({k: error[k] for k in ('title', 'detail', 'errors') if k in error})
            sensitive = [key, *(payload or {}).get('env', {}).values()]
            for value in sensitive:
                if isinstance(value, str) and value:
                    detail = detail.replace(value, '[redacted]').replace(json.dumps(value)[1:-1], '[redacted]')
        except Exception:
            pass
        if exc.code == 400 and 'no longer any instances available' in detail.lower():
            raise ProviderError(exc.code, 'The selected GPU is currently unavailable on RunPod. Choose another GPU or retry later. No GPU was allocated.') from None
        raise ProviderError(exc.code, f'{method} {url.split("?")[0]} returned HTTP {exc.code}. {detail[:1500]}') from None


class RunPod:
    def __init__(self, env):
        self.key = env['RUNPOD_API_KEY']
        self.base = 'https://api.runpod.io/v2'

    def create(self, job_id, config, key, env):
        return request_json(self.base + '/pods', self.key, 'POST', {
            'name': 'tau2-' + job_id, 'image': config['image'], 'disk': 60,
            'gpu': {'id': config['gpu'], 'count': 1}, 'ports': ['8000/http'],
            'env': {'HF_TOKEN': env.get('HF_TOKEN', ''), 'VLLM_API_KEY': key},
            'entrypoint': ['python3', '-m', 'vllm.entrypoints.openai.api_server'],
            'cmd': ['--model', MODEL, '--host', '0.0.0.0', '--port', '8000',
                    '--max-model-len', '32768', '--max-num-seqs', '1',
                    '--enable-auto-tool-choice', '--tool-call-parser', 'gemma4',
                    '--reasoning-parser', 'gemma4', '--chat-template', 'examples/tool_chat_template_gemma4.jinja',
                    '--gpu-memory-utilization', '0.90']}, timeout=90)

    def create_remote(self, job, env, remote_env):
        from dashboard.remote import BOOTSTRAP
        return request_json(self.base + '/pods', self.key, 'POST', {
            'name': 'tau2-' + job['id'], 'image': job['config']['image'], 'disk': 80,
            'gpu': {'id': job['config']['gpu'], 'count': 1},
            'env': {**remote_env, 'HF_TOKEN': env.get('HF_TOKEN', ''),
                    'OPENAI_API_KEY': env['OPENAI_API_KEY'], 'VLLM_API_KEY': secrets.token_urlsafe(32)},
            'entrypoint': ['python3'], 'cmd': ['-c', BOOTSTRAP]}, timeout=90)

    def terminate(self, pod_id):
        return request_json(self.base + '/pods/' + pod_id, self.key, 'DELETE')


class JobManager:
    def __init__(self, directory=None):
        self.directory = Path(directory or ROOT / 'runs')
        self.directory.mkdir(exist_ok=True)
        self.benchmark = Benchmark()
        self.lock = threading.RLock()
        self.processes = {}
        self.threads = {}
        self.closing = False
        self.last_sync = 0
        self.sync_lock = threading.Lock()
        # Do not silently resume model requests after a crash. Expose owned GPUs for cleanup.
        for path in self.directory.glob('*/job.json'):
            job = read_json(path)
            if job['status'] in ACTIVE and job.get('execution') != 'remote':
                (path.parent / 'cancel').touch()
                job.update(status='interrupted', error='Dashboard stopped before this job finished. Partial results are preserved.')
                atomic_json(path, job)

    def preflight(self):
        env = load_env()
        python = env.get('EVAL_PYTHON', str(ROOT / '.venv/bin/python'))
        available = Path(python).exists()
        return {'runpod_key': bool(env.get('RUNPOD_API_KEY')), 'openai_key': bool(env.get('OPENAI_API_KEY')),
                'hf_token': bool(env.get('HF_TOKEN')), 'python_available': available,
                'model': MODEL, 'user_model': DEFAULT_USER_MODEL, 'user_models': USER_MODELS, 'gpus': GPU_TYPES,
                'image': env.get('VLLM_IMAGE', DEFAULT_VLLM_IMAGE),
                'ready': bool(available and env.get('RUNPOD_API_KEY') and env.get('OPENAI_API_KEY'))}

    def get(self, job_id):
        if not job_id or any(c not in '0123456789abcdef' for c in job_id) or len(job_id) != 12:
            raise KeyError('Unknown job')
        return read_json(self.directory / job_id / 'job.json')

    def update(self, job_id, **fields):
        with self.lock:
            job = self.get(job_id)
            job.update(fields, updated_at=datetime.now(timezone.utc).isoformat())
            atomic_json(self.directory / job_id / 'job.json', job)
            return job

    def results(self, job_id):
        self.get(job_id)
        return [read_json(p) for p in sorted((self.directory / job_id).glob('result-*.json'))]

    def detail(self, job_id):
        self.sync_remote()
        job = self.get(job_id)
        results = self.results(job_id)
        active_path = self.directory / job_id / 'active.json'
        job.update(results=results, summary=summarize(results), active=read_json(active_path) if active_path.exists() and job['status'] in ACTIVE else None)
        return job

    def list(self):
        self.sync_remote()
        jobs = []
        for p in self.directory.glob('*/job.json'):
            job = read_json(p)
            job['summary'] = summarize(self.results(job['id']))
            jobs.append(job)
        return sorted(jobs, key=lambda j: j['created_at'], reverse=True)

    def launch(self, body):
        with self.lock:
            if self.closing:
                raise ValueError('Dashboard is shutting down.')
            if any(j['status'] in ACTIVE or (j.get('pod_id') and not j.get('pod_terminated')) for j in self.list()):
                raise ValueError('Finish or clean up the existing job before launching another GPU.')
            env = load_env()
            if not self.preflight()['ready']:
                raise ValueError('Set RUNPOD_API_KEY and OPENAI_API_KEY in .env and install the evaluation environment first.')
            def integer(name, default, low, high):
                value = body.get(name, default)
                if type(value) is not int or not low <= value <= high:
                    raise ValueError(f'{name} must be an integer between {low} and {high}.')
                return value
            domain = body.get('domain', 'telecom')
            if domain == 'property_mgmt':
                benchmark = PropertyBenchmark()
                split = body.get('split', 'roommates')
                if not isinstance(split, str) or split not in benchmark.splits:
                    raise ValueError('Unsupported property task split.')
                split_size = len(benchmark.splits[split])
                count = integer('task_count', split_size, split_size, split_size)
                trials = integer('trials', 1, 1, 1)
            elif domain == 'telecom':
                benchmark = self.benchmark
                split = 'test'
                count = integer('task_count', 40, 1, 40)
                trials = integer('trials', 1, 1, 10)
            else:
                raise ValueError('Unsupported evaluation domain.')
            temperature = body.get('temperature', 0)
            if type(temperature) not in (int, float) or not 0 <= temperature <= 2:
                raise ValueError('temperature must be between 0 and 2.')
            gpu = body.get('gpu', GPU_TYPES[0])
            if gpu not in GPU_TYPES:
                raise ValueError('Unsupported GPU selection.')
            thinking = body.get('thinking', False)
            if type(thinking) is not bool:
                raise ValueError('thinking must be boolean.')
            user_model = body.get('user_model', DEFAULT_USER_MODEL)
            user_args = simulator_args(user_model)
            config = {'model': MODEL, 'domain': domain, 'split': split,
                      'task_ids': benchmark.splits[split][:count], 'trials': trials,
                      'seed': integer('seed', 300, 0, 2147483647), 'max_steps': integer('max_steps', 200, 10, 500),
                      'max_tokens': integer('max_tokens', 4096, 256, 8192), 'temperature': temperature,
                      'thinking': thinking, 'gpu': gpu, 'image': self.preflight()['image'],
                      'user_model': user_model, 'user_llm_args': user_args, 'benchmark_sha256': benchmark.digest,
                      'task_timeout_seconds': 1800, 'job_timeout_seconds': integer('timeout_hours', 6, 1, 11) * 3600}
            python = env.get('EVAL_PYTHON', str(ROOT / '.venv/bin/python'))
            probe = 'from tau2.runner.simulation import run_simulation'
            if domain == 'property_mgmt':
                probe += '; from property_management.environment import get_environment, get_tasks; get_environment(); get_tasks()'
            check = subprocess.run([python, '-c', probe],
                                   cwd=ROOT, env={**env, 'TAU2_DATA_DIR': str(ROOT / 'tau2-bench/data'),
                                                  'PYTHONPATH': os.pathsep.join(filter(None, [str(ROOT / 'tau2-bench/src'), env.get('PYTHONPATH')])),
                                                  'LITELLM_LOCAL_MODEL_COST_MAP': 'True'}, capture_output=True, timeout=600)
            if check.returncode:
                raise ValueError('Evaluation dependencies are incomplete. Run scripts/setup.sh before launching.')
            job_id = uuid.uuid4().hex[:12]
            path = self.directory / job_id
            path.mkdir()
            revision = subprocess.run(['git', '-C', str(ROOT / 'tau2-bench'), 'rev-parse', 'HEAD'], capture_output=True, text=True).stdout.strip()
            config['benchmark_revision'] = revision
            atomic_json(path / 'config.json', config)
            job = {'id': job_id, 'status': 'queued', 'created_at': datetime.now(timezone.utc).isoformat(),
                   'config': config, 'pod_id': None, 'pod_terminated': False}
            atomic_json(path / 'job.json', job)
            return self.launch_remote(job, env)

    def launch_remote(self, job, env):
        from dashboard.storage import Storage
        job_id = job['id']
        try:
            storage = Storage(env)
            remote_env = storage.prepare(job)
            # Start the wall clock after packaging and credential checks, before provisioning.
            deadline = time.time() + job['config']['job_timeout_seconds']
            job['config']['deadline_epoch'] = deadline
            storage.put(job_id, 'config.json', job['config'])
            job.update(execution='remote', status='provisioning', s3_bucket=storage.bucket)
            storage.put(job_id, 'job.json', job)
            control = {'id': job_id, 'deadline_epoch': deadline + 300, 'startup_deadline_epoch': time.time() + 1800, 'pod_id': None, 'pod_terminated': False}
            storage.put(job_id, 'control.json', control)
            storage.put(job_id, 'cancel.json', {'requested': False})
            atomic_json(self.directory / job_id / 'job.json', job)
            pod = RunPod(env).create_remote(job, env, remote_env)
            control['pod_id'] = pod['id']
            storage.put(job_id, 'control.json', control)
            job.update(pod_id=pod['id'], status='warming', handed_off=True)
            storage.put(job_id, 'job.json', job)
            atomic_json(self.directory / job_id / 'job.json', job)
            return job
        except Exception as exc:
            # Never retry ambiguous GPU creation. The cloud watchdog can recover by job name.
            message = (str(exc) if isinstance(exc, (ValueError, ProviderError)) else
                       'Remote launch failed. Check AWS setup and RunPod; no automatic provisioning retry was made.')
            self.update(job_id, status='failed', error=message)
            rejected = isinstance(exc, ProviderError) and exc.status in (400, 401, 402, 403, 404, 422, 429)
            if rejected and job.get('execution') == 'remote':
                # A definitive create rejection has no pod to clean up. Preserve the
                # failure remotely so history/restarts do not show provisioning forever.
                self.update(job_id, pod_terminated=True, cleanup_error=None)
                try:
                    control.update(pod_terminated=True, cleanup_error=None)
                    storage.put(job_id, 'control.json', control)
                    storage.put(job_id, 'status.json', {'status': 'failed', 'error': message,
                                'finished_at': datetime.now(timezone.utc).isoformat()})
                except Exception:
                    pass
            if job.get('execution') == 'remote':
                try:
                    storage.put(job_id, 'cancel.json', {'requested': True})
                except Exception:
                    pass
            raise ValueError(message) from None

    def sync_remote(self):
        env = load_env()
        if not env.get('EVAL_S3_BUCKET') or time.monotonic() - self.last_sync < 5:
            return
        if not self.sync_lock.acquire(blocking=False):
            return
        try:
            from dashboard.storage import Storage
            storage = Storage(env)
            for job_id in storage.job_ids():
                path = self.directory / job_id
                if not (path / 'job.json').exists():
                    job = storage.get(job_id, 'job.json')
                    if not job or job.get('id') != job_id or job.get('execution') != 'remote':
                        continue
                    path.mkdir(exist_ok=True)
                    atomic_json(path / 'job.json', job)
                job = self.get(job_id)
                if job.get('execution') != 'remote' or job.get('s3_bucket') != storage.bucket:
                    continue
                control = storage.get(job_id, 'control.json') or {}
                snapshot = storage.get(job_id, 'snapshot.json') or {}
                cloud_status = storage.get(job_id, 'status.json') or {}
                snapshot.update(cloud_status)
                for index, result in enumerate(snapshot.get('results', [])):
                    atomic_json(path / f'result-remote-{index:04d}.json', result)
                if snapshot.get('active'):
                    atomic_json(path / 'active.json', snapshot['active'])
                fields = {k: snapshot[k] for k in ('status', 'error', 'finished_at', 'remote_started_at', 'updated_at') if k in snapshot}
                fields.update({k: control[k] for k in ('pod_id', 'pod_terminated', 'cleanup_error') if k in control})
                fields['sync_error'] = None
                self.update(job_id, **fields)
        except Exception:
            for path in self.directory.glob('*/job.json'):
                job = read_json(path)
                if job.get('execution') == 'remote':
                    self.update(job['id'], sync_error='Cloud status is unavailable. Displaying the last saved results; the remote job continues independently.')
        finally:
            self.last_sync = time.monotonic()
            self.sync_lock.release()

    def cancelled(self, job_id):
        return (self.directory / job_id / 'cancel').exists()

    def _run(self, job_id, env, python):
        path = self.directory / job_id
        config = self.get(job_id)['config']
        provider = RunPod(env)
        process = None
        final = 'failed'
        started = time.monotonic()
        try:
            self.update(job_id, status='provisioning')
            key = secrets.token_urlsafe(32)
            # Deliberately no automatic retries: a timed-out create may still allocate a GPU.
            pod = provider.create(job_id, config, key, env)
            pod_id = pod['id']
            self.update(job_id, pod_id=pod_id, status='warming')
            base = f'https://{pod_id}-8000.proxy.runpod.net/v1'
            deadline = time.monotonic() + 1800
            while True:
                if self.cancelled(job_id):
                    final = 'cancelled'
                    return
                if time.monotonic() > deadline:
                    raise RuntimeError('Model did not become ready within 30 minutes. Check RunPod container logs.')
                try:
                    models = request_json(base + '/models', key, timeout=15)
                    if MODEL in [m['id'] for m in models.get('data', [])]:
                        break
                except Exception:
                    pass
                time.sleep(3)
            self.update(job_id, status='running')
            worker_env = {**env, 'EVAL_API_BASE': base, 'EVAL_API_KEY': key,
                          'TAU2_DATA_DIR': str(ROOT / 'tau2-bench/data'), 'PYTHONUNBUFFERED': '1'}
            # The worker doesn't need access to the GPU control-plane credential.
            worker_env['RUNPOD_API_KEY'] = ''  # Also prevents dotenv reloading it.
            with (path / 'worker.log').open('w') as log:
                process = subprocess.Popen([python, '-m', 'dashboard.worker', str(path)], cwd=ROOT,
                                           env=worker_env, stdout=log, stderr=log)
                self.processes[job_id] = process
                while process.poll() is None:
                    if self.cancelled(job_id):
                        final = 'cancelled'
                        return
                    if time.monotonic() - started > config['job_timeout_seconds']:
                        raise RuntimeError('Job reached its wall-clock limit; partial results are preserved.')
                    time.sleep(1)
                if process.returncode:
                    raise RuntimeError('Evaluation process exited unexpectedly. Inspect this job’s local worker.log.')
            results = self.results(job_id)
            expected = len(config['task_ids']) * config['trials']
            final = 'completed' if len(results) == expected and all(r.get('simulation') for r in results) else 'completed_with_errors'
        except Exception as exc:
            message = safe_error(exc)
            if not self.get(job_id).get('pod_id'):
                message += ' If creation was interrupted, check RunPod for a pod named tau2-' + job_id + ' before retrying.'
            self.update(job_id, error=message)
        finally:
            if process and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
            self.processes.pop(job_id, None)
            self.update(job_id, status='cleaning')
            self.cleanup(job_id, provider)
            if self.cancelled(job_id):
                final = 'cancelled'
            self.update(job_id, status=final, finished_at=datetime.now(timezone.utc).isoformat())

    def cleanup(self, job_id, provider=None):
        job = self.get(job_id)
        if job.get('pod_id') and not job.get('pod_terminated'):
            try:
                (provider or RunPod(load_env())).terminate(job['pod_id'])
                self.update(job_id, pod_terminated=True, cleanup_error=None)
            except Exception as exc:
                self.update(job_id, cleanup_error='GPU may still be billed. Retry cleanup or terminate it in RunPod. ' + safe_error(exc))

    def cancel(self, job_id):
        job = self.get(job_id)
        if job.get('execution') == 'remote':
            from dashboard.storage import Storage
            Storage(load_env()).put(job_id, 'cancel.json', {'requested': True})
            return self.update(job_id, status='cancelling')
        if job['status'] in ACTIVE:
            (self.directory / job_id / 'cancel').touch()
            self.update(job_id, status='cancelling')
        else:
            self.cleanup(job_id)
        return self.get(job_id)

    def shutdown(self):
        self.closing = True
        for job in self.list():
            if job['status'] in ACTIVE and job.get('execution') != 'remote':
                self.cancel(job['id'])
        # Allow in-flight create/read requests to return so their pod IDs can be cleaned up.
        for thread in self.threads.values():
            thread.join(timeout=115)
