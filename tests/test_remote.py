import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from dashboard.jobs import JobManager, RunPod
from dashboard.worker import atomic_json
from dashboard.storage import Storage, bundle_source

spec = importlib.util.spec_from_file_location('watchdog', Path(__file__).parents[1] / 'terraform/watchdog.py')
watchdog = importlib.util.module_from_spec(spec)
spec.loader.exec_module(watchdog)


class RemoteTests(unittest.TestCase):
    def test_remote_payload_does_not_send_control_plane_or_local_aws_keys(self):
        job = {'id': 'abcdef123456', 'config': {'image': 'vllm/test', 'gpu': 'GPU'}}
        with patch('dashboard.jobs.request_json', return_value={'id': 'pod'}) as request:
            RunPod({'RUNPOD_API_KEY': 'control'}).create_remote(job,
                {'OPENAI_API_KEY': 'simulator', 'EVAL_AWS_SECRET_ACCESS_KEY': 'local-secret'},
                {'AWS_SESSION_TOKEN': 'temporary'})
        body = request.call_args.args[3]
        self.assertNotIn('local-secret', json.dumps(body))
        self.assertNotIn('RUNPOD_API_KEY', body['env'])
        self.assertEqual(body['env']['OPENAI_API_KEY'], 'simulator')
        self.assertEqual(body['entrypoint'], ['python3'])
        self.assertNotIn('ports', body)

    def test_restart_and_shutdown_do_not_cancel_remote_job(self):
        with tempfile.TemporaryDirectory() as directory, patch('dashboard.jobs.load_env', return_value={}):
            path = Path(directory) / 'abcdef123456'
            path.mkdir()
            atomic_json(path / 'job.json', {'id': path.name, 'execution': 'remote', 'status': 'running',
                                           'created_at': '2026', 'pod_id': 'pod', 'pod_terminated': False})
            manager = JobManager(directory)
            manager.shutdown()
            self.assertEqual(manager.get(path.name)['status'], 'running')
            self.assertFalse((path / 'cancel').exists())

    def test_sync_restores_cloud_results_on_new_local_install(self):
        job_id = 'abcdef123456'
        job = {'id': job_id, 'execution': 'remote', 'status': 'warming', 's3_bucket': 'bucket', 'created_at': '2026'}
        result = {'task_id': 'task', 'events': [], 'simulation': {'reward_info': {'reward': 1}}}
        store = MagicMock(bucket='bucket')
        store.job_ids.return_value = [job_id]
        store.get.side_effect = lambda _, name: {'job.json': job, 'control.json': {'pod_id': 'pod', 'pod_terminated': True},
            'snapshot.json': {'status': 'completed', 'results': [result]}}.get(name)
        with tempfile.TemporaryDirectory() as directory, patch('dashboard.jobs.load_env', return_value={'EVAL_S3_BUCKET': 'bucket'}), \
             patch('dashboard.storage.Storage', return_value=store):
            manager = JobManager(directory)
            detail = manager.detail(job_id)
            self.assertTrue(detail['pod_terminated'])
            self.assertEqual(detail['status'], 'completed')
            self.assertEqual(detail['summary']['passed'], 1)

    def test_watchdog_terminates_completed_or_expired_but_not_running(self):
        for status, deadline, expected in [('running', 200, 0), ('completed', 200, 1), ('running', 50, 1)]:
            with self.subTest(status=status, deadline=deadline):
                s3 = MagicMock()
                prefix = 'jobs/abcdef123456/'
                s3.get_paginator.return_value.paginate.return_value = [{'CommonPrefixes': [{'Prefix': prefix}]}]
                data = {'control.json': {'id': 'abcdef123456', 'deadline_epoch': deadline, 'pod_id': 'pod'},
                        'status.json': {'status': status}, 'cancel.json': {'requested': False}}
                s3.get_object.side_effect = lambda **kw: {'Body': io.BytesIO(json.dumps(data[kw['Key'].split('/')[-1]]).encode())}
                secret = MagicMock()
                secret.get_secret_value.return_value = {'SecretString': 'secret'}
                with patch.dict('os.environ', {'BUCKET': 'bucket', 'RUNPOD_SECRET_ARN': 'arn'}), \
                     patch.object(watchdog.boto3, 'client', side_effect=lambda kind: s3 if kind == 's3' else secret), \
                     patch.object(watchdog.time, 'time', return_value=100), \
                     patch.object(watchdog, 'urlopen') as request:
                    request.return_value.__enter__.return_value.read.return_value = b'{}'
                    watchdog.handler({}, None)
                self.assertEqual(request.call_count, expected)
                if expected:
                    writes = [json.loads(call.kwargs['Body']) for call in s3.put_object.call_args_list
                              if call.kwargs['Key'].endswith('control.json')]
                    self.assertTrue(writes[0]['pod_terminated'])

    def test_bundle_includes_telecom_and_excludes_secrets(self):
        import tarfile
        with tarfile.open(fileobj=io.BytesIO(bundle_source("property_mgmt"))) as archive:
            names = archive.getnames()
        self.assertIn('property_management/db.json', names)
        self.assertIn('property_management/environment.py', names)
        self.assertIn('dashboard/remote.py', names)
        self.assertIn('tau2-bench/data/tau2/domains/telecom/tasks.json', names)
        self.assertFalse(any('.env' in n or '.aws' in n or '__pycache__' in n for n in names))

    def test_remote_supervisor_publishes_completion_after_logs(self):
        from dashboard import remote
        class Finished(Exception):
            pass
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'examples').mkdir()
            (root / 'examples/tool_chat_template_gemma4.jinja').write_text('template')
            config = {'deadline_epoch': 9999999999, 'model': 'gemma', 'task_ids': ['roommate_same_issue', 'roommate_different_issue'], 'trials': 1}
            objects = {'config.json': config, 'control.json': {}, 'cancel.json': {'requested': False}}
            s3 = MagicMock()
            s3.get_object.side_effect = lambda **kw: {'Body': io.BytesIO(json.dumps(objects[kw['Key'].split('/')[-1]]).encode())}
            def process(cmd, **kwargs):
                proc = MagicMock(returncode=0)
                proc.poll.return_value = 0
                if 'vllm.entrypoints.openai.api_server' in cmd:
                    proc.poll.return_value = None
                    self.assertNotIn('AWS_SESSION_TOKEN', kwargs['env'])
                    self.assertNotIn('OPENAI_API_KEY', kwargs['env'])
                if 'dashboard.worker' in cmd:
                    self.assertEqual(kwargs['env']['EVAL_API_BASE'], 'http://127.0.0.1:8000/v1')
                    self.assertNotIn('AWS_SESSION_TOKEN', kwargs['env'])
                    for i, task_id in enumerate(config['task_ids']):
                        atomic_json(root / f'run/result-00-{i:03d}.json', {'task_id': task_id, 'simulation': {'reward_info': {'reward': 1-i}}, 'events': []})
                return proc
            def sleep(seconds):
                if seconds == 30:
                    raise Finished()
            with patch.object(remote, 'ROOT', root), patch.dict('os.environ', {
                    'EVAL_S3_BUCKET': 'bucket', 'EVAL_JOB_ID': 'abcdef123456', 'EVAL_IMAGE_WORKDIR': directory,
                    'VLLM_API_KEY': 'inference', 'AWS_SESSION_TOKEN': 'temporary', 'OPENAI_API_KEY': 'simulator'}), \
                 patch('boto3.client', return_value=s3), patch.object(remote.subprocess, 'run'), \
                 patch.object(remote.subprocess, 'Popen', side_effect=process), \
                 patch.object(remote, 'urlopen') as http, patch.object(remote.time, 'sleep', side_effect=sleep):
                http.return_value.__enter__.return_value = io.BytesIO(b'{"data":[{"id":"gemma"}]}')
                with self.assertRaises(Finished):
                    remote.main()
            writes = s3.put_object.call_args_list
            self.assertTrue(writes[-1].kwargs['Key'].endswith('status.json'))
            final = json.loads(writes[-1].kwargs['Body'])
            self.assertEqual(final['status'], 'completed')
            self.assertEqual(len(json.loads(writes[-2].kwargs['Body'])['results']), 2)
            self.assertTrue(any(c.kwargs['Key'].endswith('worker.log') for c in writes[:-1]))

    def test_capacity_rejection_is_saved_remotely_without_cleanup_loop(self):
        from dashboard.jobs import ProviderError
        with tempfile.TemporaryDirectory() as directory, patch('dashboard.jobs.load_env', return_value={}):
            manager = JobManager(directory)
            job = {'id': 'abcdef123456', 'status': 'queued', 'created_at': '2026',
                   'config': {'job_timeout_seconds': 3600}, 'pod_id': None}
            path = Path(directory) / job['id']
            path.mkdir()
            atomic_json(path / 'job.json', job)
            store = MagicMock(bucket='bucket')
            store.prepare.return_value = {}
            with patch('dashboard.storage.Storage', return_value=store), \
                 patch.object(RunPod, 'create_remote', side_effect=ProviderError(400, 'GPU unavailable')):
                with self.assertRaisesRegex(ValueError, 'GPU unavailable'):
                    manager.launch_remote(job, {'RUNPOD_API_KEY': 'fake'})
            self.assertTrue(manager.get(job['id'])['pod_terminated'])
            states = [c.args[2] for c in store.put.call_args_list if c.args[1] == 'status.json']
            self.assertEqual(states[-1]['status'], 'failed')

    def test_provider_error_redacts_credentials(self):
        from dashboard.jobs import request_json, ProviderError
        from urllib.error import HTTPError
        error = HTTPError('https://api.runpod.io/v2/pods', 422, 'bad', {},
                          io.BytesIO(b'{"detail":"Invalid secret-value and bearer-value"}'))
        with patch('dashboard.jobs.urlopen', side_effect=error):
            with self.assertRaises(ProviderError) as caught:
                request_json('https://api.runpod.io/v2/pods', 'bearer-value', 'POST',
                             {'env': {'OPENAI_API_KEY': 'secret-value'}})
        self.assertNotIn('secret-value', str(caught.exception))
        self.assertNotIn('bearer-value', str(caught.exception))
        self.assertIn('422', str(caught.exception))

    def test_sso_rejected_before_gpu_or_source_upload(self):
        store = object.__new__(Storage)
        store.env = {'EVAL_WATCHDOG_FUNCTION': 'watchdog', 'EVAL_WORKER_ROLE_ARN': 'role'}
        store.session = MagicMock()
        store.session.client.return_value.invoke.return_value = {'Payload': io.BytesIO(b'{"ready":true}')}
        store.session.client.return_value.get_caller_identity.return_value = {'Arn': 'arn:aws:sts::123:assumed-role/role/user'}
        with self.assertRaisesRegex(ValueError, 'one hour'):
            store.prepare({'id': 'abcdef123456', 'config': {'job_timeout_seconds': 21600}})


if __name__ == '__main__':
    unittest.main()
