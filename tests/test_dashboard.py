import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from dashboard.benchmark import ROOT, Benchmark, reference_status, summarize
from dashboard.jobs import JobManager, RunPod
from dashboard.worker import atomic_json


class BenchmarkTests(unittest.TestCase):
    def setUp(self):
        self.b = Benchmark()

    def test_real_split_and_taxonomy(self):
        c = self.b.catalog()
        self.assertEqual(c['counts']['test'], 40)
        self.assertEqual(c['counts']['train'], 74)
        self.assertEqual(len(c['issues']), 3)
        self.assertEqual(len(c['faults']), 19)
        self.assertFalse(set(self.b.splits['test']) & set(self.b.splits['train']))
        for t in c['tasks']:
            full = self.b.task(t['id'])
            self.assertTrue(full['evaluation_criteria']['actions'])
            self.assertTrue(full['evaluation_criteria']['env_assertions'])
            self.assertTrue(full['faults'])

    def test_reference_diagnostics_do_not_mark_read_calls_wrong(self):
        actions = [{'name': 'fix', 'requestor': 'assistant', 'arguments': {'id': 'a'}}]
        self.assertEqual(reference_status({'name': 'inspect', 'requestor': 'assistant', 'arguments': {}}, actions), 'unscored')
        self.assertEqual(reference_status({'name': 'fix', 'requestor': 'assistant', 'arguments': {'id': 'b'}}, actions), 'argument_mismatch')
        self.assertEqual(reference_status({'name': 'fix', 'requestor': 'assistant', 'arguments': {'id': 'a'}}, actions), 'reference_match')
        self.assertEqual(reference_status({'name': 'fix', 'requestor': 'user', 'arguments': {'id': 'a'}}, actions), 'unscored')

    def test_weighted_agent_throughput_excludes_simulator_and_missing_usage(self):
        events = [{'kind':'generation','role':'assistant','completion_tokens':20,'duration_seconds':1},
                  {'kind':'generation','role':'assistant','completion_tokens':80,'duration_seconds':4},
                  {'kind':'generation','role':'user','completion_tokens':9999,'duration_seconds':1},
                  {'kind':'generation','role':'assistant','completion_tokens':None,'duration_seconds':30}]
        result = summarize([{'simulation': {'reward_info': {'reward': 1}}, 'events': events}, {'error':'bad','events':[]}])
        self.assertEqual(result['tokens_per_second'],20)
        self.assertEqual(result['errors'],1)
        self.assertEqual(result['success_rate'],1)
        self.assertIsNone(summarize([])['tokens_per_second'])


class JobTests(unittest.TestCase):
    def setUp(self):
        self.env_patch = patch('dashboard.jobs.load_env', return_value={})
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.manager = JobManager(self.temp.name)
        self.id = 'abcdef123456'
        self.path = Path(self.temp.name) / self.id
        self.path.mkdir()
        config = {'gpu':'NVIDIA RTX A6000','image':'vllm/vllm-openai:latest','task_ids':['x'],'trials':1,'job_timeout_seconds':3600}
        atomic_json(self.path/'job.json', {'id':self.id,'status':'queued','created_at':'2026-01-01', 'config':config, 'pod_id':None,'pod_terminated':False})
        atomic_json(self.path/'config.json',config)

    def tearDown(self):
        self.temp.cleanup()

    def test_missing_credentials_never_launch(self):
        self.path.joinpath('job.json').unlink()
        with patch('dashboard.jobs.load_env',return_value={}):
            with self.assertRaises(ValueError):
                self.manager.launch({})

    def test_simulator_selection_is_validated_and_recorded_before_provisioning(self):
        from types import SimpleNamespace
        self.manager.update(self.id, status='failed')
        with patch('dashboard.jobs.load_env',return_value={'RUNPOD_API_KEY':'fake','OPENAI_API_KEY':'fake'}), \
             patch('dashboard.jobs.subprocess.run',return_value=SimpleNamespace(returncode=0,stdout='revision')), \
             patch.object(self.manager, 'launch_remote', side_effect=lambda job, env: job):
            with self.assertRaises(ValueError):
                self.manager.launch({'user_model':'gpt-6.1-luna'})
            job=self.manager.launch({'user_model':'gpt-6-luna', 'task_count':1})
        self.assertEqual(job['config']['user_model'],'gpt-6-luna')
        self.assertEqual(job['config']['user_llm_args']['extra_body']['reasoning_effort'],'none')
        self.assertEqual(self.manager.get(job['id'])['config'],job['config'])

    def test_property_launch_contract(self):
        from types import SimpleNamespace
        from dashboard.benchmark import PropertyBenchmark
        self.manager.update(self.id, status='failed')
        with patch('dashboard.jobs.load_env', return_value={'RUNPOD_API_KEY':'fake','OPENAI_API_KEY':'fake'}), \
             patch('dashboard.jobs.subprocess.run', return_value=SimpleNamespace(returncode=0, stdout='revision')), \
             patch.object(self.manager, 'launch_remote', side_effect=lambda job, env: job):
            for invalid in ({'task_count': 1}, {'trials': 2}):
                with self.assertRaises(ValueError):
                    self.manager.launch({'domain': 'property_mgmt', **invalid})
            full = self.manager.launch({'domain': 'property_mgmt', 'split': 'base',
                                        'task_count': len(PropertyBenchmark().splits['base'])})
            self.assertEqual(full['config']['task_ids'], PropertyBenchmark().splits['base'])
            self.manager.update(full['id'], status='completed')
            history = self.manager.launch({'domain': 'property_mgmt', 'split': 'repair_history'})
            self.assertEqual(history['config']['task_ids'], ['repair_under_warranty', 'related_past_repair'])
            self.manager.update(history['id'], status='completed')
            config = self.manager.launch({'domain':'property_mgmt'})['config']
        self.assertEqual(config['task_ids'], ['roommate_same_issue', 'roommate_different_issue'])
        self.assertEqual(config['trials'], 1)
        self.assertEqual(config['benchmark_sha256'], PropertyBenchmark().digest)

    def test_ui_property_counts_match_splits(self):
        import re
        from dashboard.benchmark import PropertyBenchmark
        source = (ROOT / 'dashboard/static/app.js').read_text()
        options = re.findall(r"split:'(\w+)', label:'[^']+', count:(\d+)", source)
        self.assertTrue(options)
        splits = PropertyBenchmark().splits
        for split, count in options:
            self.assertEqual(int(count), len(splits[split]), split)

    def test_path_traversal_rejected(self):
        with self.assertRaises(KeyError):
            self.manager.get('../../.env')

    def test_cancel_during_warmup_cleans_created_gpu(self):
        self.path.joinpath('cancel').touch()
        with patch.object(RunPod,'create',return_value={'id':'test-pod'}), patch.object(RunPod,'terminate') as terminate:
            self.manager._run(self.id, {'RUNPOD_API_KEY':'fake'}, 'unused-python')
            terminate.assert_called_once_with('test-pod')
        job=self.manager.get(self.id)
        self.assertEqual(job['status'],'cancelled')
        self.assertTrue(job['pod_terminated'])

    def test_cleanup_failure_remains_visible_and_retryable(self):
        self.manager.update(self.id,pod_id='test-pod',status='failed')
        with patch.object(RunPod,'terminate',side_effect=RuntimeError('Unavailable')),patch('dashboard.jobs.load_env',return_value={'RUNPOD_API_KEY':'fake'}):
            self.manager.cleanup(self.id)
        self.assertFalse(self.manager.get(self.id)['pod_terminated'])
        self.assertIn('GPU may still be billed',self.manager.get(self.id)['cleanup_error'])
        with patch.object(RunPod,'terminate'),patch('dashboard.jobs.load_env',return_value={'RUNPOD_API_KEY':'fake'}):
            self.manager.cancel(self.id)
        self.assertTrue(self.manager.get(self.id)['pod_terminated'])

    def test_restart_preserves_pod_and_partial_results(self):
        self.manager.update(self.id,status='running',pod_id='test-pod')
        atomic_json(self.path/'result-00-000.json',{'task_id':'x','error':'partial','events':[]})
        recovered=JobManager(self.temp.name)
        self.assertEqual(recovered.get(self.id)['status'],'interrupted')
        self.assertEqual(recovered.get(self.id)['pod_id'],'test-pod')
        self.assertEqual(len(recovered.results(self.id)),1)

    def test_create_uses_v2_and_separates_credentials(self):
        provider=RunPod({'RUNPOD_API_KEY':'control-secret'})
        with patch('dashboard.jobs.request_json',return_value={'id':'pod'}) as request:
            provider.create(self.id,self.manager.get(self.id)['config'],'inference-secret',{'OPENAI_API_KEY':'simulator-secret'})
        args=request.call_args.args
        self.assertEqual(args[0],'https://api.runpod.io/v2/pods')
        body=args[3]
        self.assertNotIn('control-secret',json.dumps(body))
        self.assertNotIn('simulator-secret',json.dumps(body))
        self.assertEqual(body['env']['VLLM_API_KEY'],'inference-secret')
        self.assertIn('gemma4',body['cmd'])

    def test_finished_worker_terminates_gpu_and_preserves_results(self):
        from unittest.mock import Mock
        process = Mock(returncode=0)
        process.poll.return_value = 0
        atomic_json(self.path/'result-00-000.json', {'task_id':'x','events':[], 'simulation':{'reward_info':{'reward':1}}})
        with patch.object(RunPod,'create',return_value={'id':'test-pod'}), \
             patch.object(RunPod,'terminate') as terminate, \
             patch('dashboard.jobs.request_json',return_value={'data':[{'id':'google/gemma-4-E4B-it'}]}), \
             patch('dashboard.jobs.subprocess.Popen',return_value=process):
            self.manager._run(self.id, {'RUNPOD_API_KEY':'fake'}, 'unused-python')
        terminate.assert_called_once_with('test-pod')
        self.assertEqual(self.manager.get(self.id)['status'],'completed')
        self.assertEqual(self.manager.detail(self.id)['summary']['passed'],1)

    def test_worker_start_failure_also_terminates_gpu(self):
        with patch.object(RunPod,'create',return_value={'id':'test-pod'}), \
             patch.object(RunPod,'terminate') as terminate, \
             patch('dashboard.jobs.request_json',return_value={'data':[{'id':'google/gemma-4-E4B-it'}]}), \
             patch('dashboard.jobs.subprocess.Popen',side_effect=OSError('cannot start')):
            self.manager._run(self.id, {'RUNPOD_API_KEY':'fake'}, 'unused-python')
        terminate.assert_called_once_with('test-pod')
        self.assertEqual(self.manager.get(self.id)['status'],'failed')
        self.assertTrue(self.manager.get(self.id)['pod_terminated'])


if __name__=='__main__':
    unittest.main()
