"""Offline integration through the real tau2 orchestrator, tools, and evaluator.

Only provider generation is replaced. These scripted reference completions are
not model evaluations and are never stored in the dashboard's real runs folder.
"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from dashboard.benchmark import Benchmark, ROOT
from dashboard.worker import atomic_json, main

os.environ['TAU2_DATA_DIR'] = str(ROOT/'tau2-bench/data')
os.environ['LITELLM_LOCAL_MODEL_COST_MAP'] = 'True'


class WorkerTests(unittest.TestCase):
    def test_property_tasks_save_scored_traces(self):
        from dashboard.benchmark import PropertyBenchmark
        from property_management.simulate import emit_replies, say, scripted_nl_checks, scripted_replies

        pilot = PropertyBenchmark()
        task_ids = pilot.splits['base']
        agents, users = [], []
        for task_id in task_ids:
            agent, user = scripted_replies(task_id)
            agents.extend(agent)
            users.extend(user)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            atomic_json(path / 'config.json', {
                'domain': 'property_mgmt', 'benchmark_sha256': pilot.digest,
                'task_ids': task_ids, 'trials': 1, 'model': 'google/gemma-4-E4B-it',
                'user_model': 'gpt-4.1-2025-04-14', 'temperature': 0, 'max_tokens': 4096,
                'thinking': False, 'max_steps': 60, 'seed': 300, 'task_timeout_seconds': 30,
            })
            with patch.dict(os.environ, {'EVAL_API_BASE': 'http://unused/v1', 'EVAL_API_KEY': 'fake'}), \
                 patch('tau2.agent.llm_agent.generate', side_effect=emit_replies(agents)), \
                 patch('tau2.user.user_simulator.generate', side_effect=emit_replies(users)), \
                 patch('tau2.evaluator.evaluator_nl_assertions.NLAssertionsEvaluator.evaluate_nl_assertions',
                       side_effect=scripted_nl_checks), \
                 patch('tau2.evaluator.evaluator_communicate.generate',
                       return_value=say('{"reasoning":"Appointment communicated","met":true}')):
                main(directory)
            results = [json.loads(p.read_text()) for p in sorted(path.glob('result-*.json'))]
            self.assertEqual([r['task_id'] for r in results], task_ids)
            for result in results:
                self.assertNotIn('error', result, result.get('error'))
                self.assertEqual(result['simulation']['reward_info']['reward'], 1)
                self.assertEqual(result['task_spec']['id'], result['task_id'])
                # A task whose correct outcome is no write (such as a deposit question) has no reference action.
                if result['task_spec']['evaluation_criteria']['actions']:
                    self.assertTrue(any(e.get('reference_status') == 'reference_match' for e in result['events']))

    def test_reference_rollouts_and_telemetry(self):
        from tau2.data_model.message import AssistantMessage, ToolCall
        b=Benchmark()
        # Includes one all-device task and one task requiring support-side writes.
        for model, task_id in [(model, task_id) for model in ('gpt-6-luna', 'gpt-4.1-2025-04-14') for task_id in b.splits['test'][:2]]:
            with self.subTest(task=task_id, model=model), tempfile.TemporaryDirectory() as directory:
                path=Path(directory)
                actions=list(b.tasks[task_id]['evaluation_criteria']['actions'])
                cursor=0
                def generate(role, **kwargs):
                    nonlocal cursor
                    if cursor == len(actions):
                        return AssistantMessage(role='assistant',content='###STOP###' if role=='user' else 'Your service should now work.',usage={'completion_tokens':6,'prompt_tokens':10})
                    action=actions[cursor]
                    if action['requestor'] != role:
                        return AssistantMessage(role='assistant',content='Please continue with the next step.',usage={'completion_tokens':8,'prompt_tokens':10})
                    cursor+=1
                    return AssistantMessage(role='assistant',tool_calls=[ToolCall(id=f'call-{cursor}',name=action['name'],arguments=action['arguments'])],usage={'completion_tokens':12,'prompt_tokens':20})
                config={'benchmark_sha256':b.digest,'task_ids':[task_id],'trials':1,'model':'google/gemma-4-E4B-it',
                        'user_model':model,'temperature':0,'max_tokens':4096,'thinking':False,'max_steps':200,'seed':300,'task_timeout_seconds':30}
                atomic_json(path/'config.json',config)
                with patch.dict(os.environ,{'EVAL_API_BASE':'http://unused/v1','EVAL_API_KEY':'fake'}), \
                     patch('tau2.agent.llm_agent.generate',side_effect=lambda **kw: generate('assistant',**kw)), \
                     patch('tau2.user.user_simulator.generate',side_effect=lambda **kw: generate('user',**kw)):
                    main(directory)
                result=json.loads((path/'result-00-000.json').read_text())
                self.assertNotIn('error',result,result.get('error'))
                self.assertEqual(result['simulation']['reward_info']['reward'],1)
                self.assertEqual(len([e for e in result['events'] if e['kind']=='tool']),len(actions))
                for e in result['events']:
                    self.assertGreaterEqual(e['duration_seconds'],0)
                    self.assertIn('timestamp',e)
                    if e['kind']=='tool':
                        self.assertFalse(e['error'])
                        self.assertEqual(e['reference_status'],'reference_match')
                    else:
                        self.assertIsNotNone(e['tokens_per_second'])
                self.assertFalse((path/'active.json').exists())

    def test_agent_request_drops_text_from_tool_call_turns_but_transcript_keeps_it(self):
        from dashboard.benchmark import PropertyBenchmark
        from tau2.data_model.message import AssistantMessage, ToolCall

        pilot = PropertyBenchmark()
        task_id = 'wrong_unit_request'
        mixed_text = 'Let me look up your record.'
        agent_turns = 0
        sent_histories = []

        def agent(**kwargs):
            nonlocal agent_turns
            sent_histories.append(kwargs['messages'])
            agent_turns += 1
            if agent_turns == 1:
                return AssistantMessage(role='assistant', content=mixed_text, tool_calls=[ToolCall(
                    id='call-1', name='find_tenant_by_email', arguments={'email': 'alex.rivera@example.com'})])
            return AssistantMessage(role='assistant', content='Thanks, that is all I can do today.')

        def user(**kwargs):
            return AssistantMessage(role='assistant', content='###STOP###' if agent_turns >= 2 else 'Hi, my email is alex.rivera@example.com.')

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            atomic_json(path/'config.json', {
                'domain': 'property_mgmt', 'benchmark_sha256': pilot.digest, 'task_ids': [task_id], 'trials': 1,
                'model': 'google/gemma-4-E4B-it', 'user_model': 'gpt-6-luna', 'temperature': 0, 'max_tokens': 4096,
                'thinking': False, 'max_steps': 200, 'seed': 300, 'task_timeout_seconds': 30})
            with patch.dict(os.environ, {'EVAL_API_BASE': 'http://unused/v1', 'EVAL_API_KEY': 'fake'}), \
                 patch('tau2.agent.llm_agent.generate', side_effect=agent), \
                 patch('tau2.user.user_simulator.generate', side_effect=user), \
                 patch('tau2.evaluator.evaluator_communicate.generate',
                       side_effect=lambda **kw: AssistantMessage(role='assistant', content='{"reasoning": "-", "met": false}')):
                main(directory)
            result = json.loads((path/'result-00-000.json').read_text())

        self.assertNotIn('error', result, result.get('error'))
        later = sent_histories[1]
        mixed = [m for m in later if isinstance(m, AssistantMessage) and m.tool_calls]
        self.assertEqual(len(mixed), 1)
        self.assertIsNone(mixed[0].content)
        transcript = [m for m in result['simulation']['messages'] if m['role'] == 'assistant' and m.get('tool_calls')]
        self.assertEqual(transcript[0]['content'], mixed_text)


if __name__=='__main__':
    unittest.main()
