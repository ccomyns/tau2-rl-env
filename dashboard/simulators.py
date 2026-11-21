"""Supported customer simulators and their explicit request settings."""
DEFAULT_USER_MODEL = 'gpt-6-luna'
USER_MODELS = {
    'gpt-6-luna': 'GPT-6 Luna',
    'gpt-4.1-2025-04-14': 'GPT-4.1 · legacy comparison',
}


def simulator_args(model):
    if not isinstance(model, str) or model not in USER_MODELS:
        raise ValueError('Unsupported customer simulator. Choose GPT-6 Luna or GPT-4.1.')
    args = {'temperature': 0, 'timeout': 180, 'num_retries': 1}
    if model == 'gpt-6-luna':
        # The checkout pins a LiteLLM version predating this model. Forward the
        # documented parameter unchanged rather than relying on its model map.
        # Luna function calling on Chat Completions requires reasoning=none.
        args['extra_body'] = {'reasoning_effort': 'none'}
    return args
