"""RunPod supervisor: install an isolated evaluator, serve Gemma, persist progress."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from urllib.request import Request, urlopen

from dashboard.benchmark import ROOT, read_json
from dashboard.storage import utc_now

# Executed by the base vLLM image before any project dependencies are installed.
BOOTSTRAP = '''import hashlib,io,os,tarfile,urllib.request
from pathlib import Path
raw=urllib.request.urlopen(os.environ['EVAL_SOURCE_URL'],timeout=120).read()
assert hashlib.sha256(raw).hexdigest()==os.environ['EVAL_SOURCE_SHA256'], 'Source digest mismatch'
root=Path('/tmp/tau2-eval'); root.mkdir(exist_ok=True)
with tarfile.open(fileobj=io.BytesIO(raw),mode='r:gz') as archive:
    archive.extractall(root,filter='data')
os.environ['EVAL_IMAGE_WORKDIR']=os.getcwd()
os.chdir(root)
os.execvpe('python3',['python3','-m','dashboard.remote'],os.environ)
'''


def stop(process):
    if process and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def main():
    # boto3 is installed into the image's interpreter; evaluator dependencies go in a venv.
    subprocess.run([sys.executable, '-m', 'pip', 'install', 'boto3>=1.35,<2'], check=True, timeout=180)
    import boto3
    from botocore.config import Config
    s3 = boto3.client('s3', config=Config(connect_timeout=10, read_timeout=30, retries={'max_attempts': 2}))
    bucket = os.environ['EVAL_S3_BUCKET']
    prefix = 'jobs/' + os.environ['EVAL_JOB_ID'] + '/'
    path = ROOT / 'run'
    path.mkdir(exist_ok=True)
    config = json.loads(s3.get_object(Bucket=bucket, Key=prefix+'config.json')['Body'].read())
    (path / 'config.json').write_text(json.dumps(config))
    deadline = config['deadline_epoch']
    state = {'status': 'warming', 'remote_started_at': utc_now()}
    worker = server = installer = None

    def publish():
        results = [read_json(p) for p in sorted(path.glob('result-*.json'))]
        try:
            active = read_json(path / 'active.json')
        except FileNotFoundError:
            active = None
        snapshot = {**state, 'updated_at': utc_now(), 'results': results, 'active': active}
        s3.put_object(Bucket=bucket, Key=prefix+'snapshot.json', Body=json.dumps(snapshot).encode(),
                      ContentType='application/json')
        s3.put_object(Bucket=bucket, Key=prefix+'status.json',
                      Body=json.dumps({**state, 'updated_at': snapshot['updated_at']}).encode(),
                      ContentType='application/json')

    def check():
        control = json.loads(s3.get_object(Bucket=bucket, Key=prefix+'control.json')['Body'].read())
        cancelled = json.loads(s3.get_object(Bucket=bucket, Key=prefix+'cancel.json')['Body'].read()).get('requested', False)
        if cancelled:
            state['status'] = 'cancelled'
            raise RuntimeError('Job cancelled.')
        if time.time() >= deadline:
            raise RuntimeError('Job reached its wall-clock deadline.')

    try:
        publish()
        # Avoid changing vLLM's torch/transformers/Pydantic dependencies.
        subprocess.run([sys.executable, '-m', 'pip', 'install', 'uv'], check=True, timeout=180)
        install_cmd = [sys.executable, '-m', 'uv', 'venv', '--python', '3.13', '--managed-python', str(ROOT / '.eval-venv')]
        with (path / 'install.log').open('w') as log:
            for cmd in (install_cmd, [sys.executable, '-m', 'uv', 'pip', 'install', '--python',
                                     str(ROOT / '.eval-venv/bin/python'), '-r', 'requirements.txt']):
                installer = subprocess.Popen(cmd, cwd=ROOT, stdout=log, stderr=log)
                while installer.poll() is None:
                    check()
                    publish()
                    time.sleep(5)
                if installer.returncode:
                    raise RuntimeError('Remote dependency installation failed; see install.log.')
        serving_cmd = [sys.executable, '-m', 'vllm.entrypoints.openai.api_server',
                       '--model', config['model'], '--host', '127.0.0.1', '--port', '8000',
                       '--max-model-len', '32768', '--max-num-seqs', '1',
                       '--enable-auto-tool-choice', '--tool-call-parser', 'gemma4',
                       '--reasoning-parser', 'gemma4', '--gpu-memory-utilization', '0.90']
        candidates = [Path(os.environ.get('EVAL_IMAGE_WORKDIR', '/')),
                      Path('/app'), Path('/vllm-workspace'), Path('/workspace')]
        template = next((base / 'examples/tool_chat_template_gemma4.jinja' for base in candidates
                         if (base / 'examples/tool_chat_template_gemma4.jinja').exists()), None)
        if template is None:
            raise RuntimeError('Serving image is missing the Gemma 4 tool template. Use a compatible vLLM image.')
        serving_cmd += ['--chat-template', str(template)]
        serving_env = {k: v for k, v in os.environ.items() if not k.startswith(('AWS_', 'EVAL_')) and k != 'OPENAI_API_KEY'}
        with (path / 'vllm.log').open('w') as serving_log, (path / 'worker.log').open('w') as log:
            server = subprocess.Popen(serving_cmd, env=serving_env, stdout=serving_log, stderr=serving_log)
            warm_deadline = min(deadline, time.time() + 1800)
            while True:
                check()
                if server.poll() is not None:
                    raise RuntimeError('vLLM exited while loading the model; see vllm.log.')
                if time.time() >= warm_deadline:
                    raise RuntimeError('Model loading exceeded 30 minutes.')
                try:
                    req = Request('http://127.0.0.1:8000/v1/models', headers={'Authorization': 'Bearer '+os.environ['VLLM_API_KEY']})
                    with urlopen(req, timeout=10) as response:
                        models = json.load(response)
                    if config['model'] in [m['id'] for m in models.get('data', [])]:
                        break
                except Exception:
                    pass
                publish()
                time.sleep(5)
            worker_env = {k: v for k, v in os.environ.items() if not k.startswith(('AWS_', 'EVAL_'))}
            worker_env.update(EVAL_API_BASE='http://127.0.0.1:8000/v1', EVAL_API_KEY=os.environ['VLLM_API_KEY'],
                              TAU2_DATA_DIR=str(ROOT / 'tau2-bench/data'), PYTHONUNBUFFERED='1')
            worker = subprocess.Popen([str(ROOT / '.eval-venv/bin/python'), '-m', 'dashboard.worker', str(path)],
                                      cwd=ROOT, env=worker_env, stdout=log, stderr=log)
            state['status'] = 'running'
            while worker.poll() is None:
                check()
                publish()
                time.sleep(5)
            if worker.returncode:
                raise RuntimeError('Evaluation process failed; see worker.log.')
            results = [read_json(p) for p in path.glob('result-*.json')]
            state['status'] = ('completed' if len(results) == len(config['task_ids'])*config['trials']
                               and all(r.get('simulation') for r in results) else 'completed_with_errors')
    except Exception as exc:
        # Error strings from SDKs may include signed URLs: publish only known local errors.
        state['status'] = 'cancelled' if state['status'] == 'cancelled' else 'failed'
        state['error'] = str(exc) if type(exc) is RuntimeError else f'{type(exc).__name__}: remote supervisor failed; inspect pod logs.'
    finally:
        for process in (installer, worker, server):
            stop(process)
        state['finished_at'] = utc_now()
        # Keep terminal state private until all final artifacts have been uploaded.
        # The independent watchdog terminates this pod after seeing a terminal snapshot.
        for attempt in range(12):
            try:
                for log_path in path.glob('*.log'):
                    raw = log_path.read_text(errors='replace')[-2_000_000:]
                    for name, value in os.environ.items():
                        if value and any(part in name for part in ('KEY', 'TOKEN', 'SECRET', 'URL')):
                            raw = raw.replace(value, '[redacted]')
                    s3.put_object(Bucket=bucket, Key=prefix+log_path.name, Body=raw.encode())
                publish()
                break
            except Exception:
                time.sleep(5)
        # Stay alive until the watchdog deletes the pod; avoid container restart loops.
        while True:
            time.sleep(30)


if __name__ == '__main__':
    main()
