"""Check the actual pinned LiteLLM/OpenAI transport without making API requests."""
import json
import os
import unittest

os.environ['LITELLM_LOCAL_MODEL_COST_MAP'] = 'True'

from dashboard.simulators import DEFAULT_USER_MODEL, simulator_args


class SimulatorTests(unittest.TestCase):
    def test_supported_models(self):
        self.assertEqual(DEFAULT_USER_MODEL, 'gpt-6-luna')
        self.assertNotIn('extra_body', simulator_args('gpt-4.1-2025-04-14'))
        for model in ('gpt-6.1-luna', 'gpt-6-luns', None, {}):
            with self.assertRaises(ValueError):
                simulator_args(model)

    def test_luna_tool_request_through_actual_transport(self):
        import httpx
        from openai import OpenAI
        from tau2.data_model.message import SystemMessage, UserMessage
        from tau2.domains.telecom.environment import get_environment
        from tau2.utils.llm_utils import generate
        requests = []
        def handle(request):
            requests.append(json.loads(request.content))
            return httpx.Response(200, json={
                'id':'chatcmpl-offline', 'object':'chat.completion', 'created':1,
                'model':'gpt-6-luna',
                'choices':[{'index':0, 'finish_reason':'tool_calls', 'message':{
                    'role':'assistant','content':None,'tool_calls':[{'id':'call-1','type':'function','function':{
                        'name':'get_status_bar','arguments':'{}'}}]}}],
                'usage':{'prompt_tokens':20,'completion_tokens':5,'total_tokens':25}})
        with httpx.Client(transport=httpx.MockTransport(handle)) as http:
            client = OpenAI(api_key='offline-test', base_url='https://offline.invalid/v1', http_client=http)
            result = generate(model='openai/gpt-6-luna', client=client,
                              messages=[SystemMessage(role='system',content='Operate a phone.'),
                                        UserMessage(role='user',content='Check the status bar.')],
                              tools=get_environment().get_user_tools(), **simulator_args('gpt-6-luna'))
        self.assertEqual(len(requests),1)
        self.assertEqual(requests[0]['model'],'gpt-6-luna')
        self.assertEqual(requests[0]['reasoning_effort'],'none')
        self.assertTrue(requests[0]['tools'])
        self.assertEqual(requests[0]['tool_choice'],'auto')
        self.assertEqual(result.tool_calls[0].name,'get_status_bar')
        self.assertEqual(result.usage['completion_tokens'],5)


if __name__ == '__main__':
    unittest.main()
