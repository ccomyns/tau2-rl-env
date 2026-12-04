"""One isolated evaluation process. Secrets arrive through env, never job JSON."""
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from dashboard.benchmark import Benchmark, PropertyBenchmark, reference_status
from dashboard.simulators import simulator_args


def atomic_json(path, value):
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(value, indent=2, default=str))
    temp.replace(path)


def without_mixed_turns(messages):
    """Copy of the history with text dropped from assistant turns that also call tools.

    With vLLM's Gemma 4 tool template, a past turn holding both text and a tool
    call makes the model return an empty reply on its next turn. Only the request
    to the agent model changes; the saved transcript keeps the text for scoring.
    """
    from tau2.data_model.message import AssistantMessage
    return [m.model_copy(update={'content': None})
            if isinstance(m, AssistantMessage) and m.content and m.tool_calls else m
            for m in messages]


def install_agent_history_filter():
    import tau2.agent.llm_agent as llm_agent
    generate = llm_agent.generate
    if getattr(generate, 'filters_mixed_turns', False) is True:
        return
    def filtered(*args, messages, **kwargs):
        return generate(*args, messages=without_mixed_turns(messages), **kwargs)
    filtered.filters_mixed_turns = True
    llm_agent.generate = filtered


def main(directory):
    # Import before provisioning in the parent preflight as well.
    from tau2.agent.llm_agent import LLMAgent
    install_agent_history_filter()
    from tau2.user.user_simulator import UserSimulator
    from tau2.data_model.tasks import Task
    from tau2.orchestrator.orchestrator import Orchestrator
    from tau2.runner.simulation import run_simulation
    from loguru import logger
    logger.remove()  # Provider logs can contain request headers; retain structured errors instead.

    path = Path(directory)
    config = json.loads((path / 'config.json').read_text())
    domain = config.get('domain', 'telecom')
    if domain == 'property_mgmt':
        from property_management.environment import get_environment, register_domain
        register_domain()
        benchmark = PropertyBenchmark()
    elif domain == 'telecom':
        from tau2.domains.telecom.environment import get_environment
        benchmark = Benchmark()
    else:
        raise ValueError('Unsupported evaluation domain.')
    if config['benchmark_sha256'] != benchmark.digest:
        raise RuntimeError('Benchmark changed after launch; refusing a different dataset.')
    for trial in range(config['trials']):
        for index, task_id in enumerate(config['task_ids']):
            if (path / 'cancel').exists():
                return
            started = time.perf_counter()
            events = []
            result = {'task_id': task_id, 'trial': trial, 'events': events}
            output = path / f'result-{trial:02d}-{index:03d}.json'
            active = {'task_id': task_id, 'trial': trial, 'index': index, 'events': events}
            atomic_json(path / 'active.json', active)

            if domain == 'property_mgmt':
                active['task_spec'] = result['task_spec'] = benchmark.tasks[task_id]

            def emit(event):
                events.append(event)
                atomic_json(path / 'active.json', active)

            def instrument(participant, role):
                original = participant.generate_next_message
                def generate(*args, **kwargs):
                    if (path / 'cancel').exists():
                        raise RuntimeError('Job cancelled before the next model request.')
                    start = time.perf_counter()
                    timestamp = datetime.now(timezone.utc).isoformat()
                    try:
                        message, state = original(*args, **kwargs)
                        elapsed = time.perf_counter() - start
                        usage = message.usage or {}
                        emit({'kind': 'generation', 'role': role, 'timestamp': timestamp,
                              'offset_seconds': start - started, 'duration_seconds': elapsed,
                              'completion_tokens': usage.get('completion_tokens'),
                              'prompt_tokens': usage.get('prompt_tokens'),
                              'tokens_per_second': usage['completion_tokens'] / elapsed if usage.get('completion_tokens') is not None and elapsed else None,
                              'message': message.model_dump(mode='json')})
                        return message, state
                    except Exception as exc:
                        emit({'kind': 'generation', 'role': role, 'timestamp': timestamp,
                              'offset_seconds': start - started, 'duration_seconds': time.perf_counter() - start,
                              'error': safe_error(exc)})
                        raise
                participant.generate_next_message = generate

            try:
                task = Task.model_validate(benchmark.tasks[task_id])
                env = get_environment()
                agent = LLMAgent(tools=env.get_tools(), domain_policy=env.get_policy(),
                                 llm='openai/' + config['model'], llm_args={
                                     'api_base': os.environ['EVAL_API_BASE'], 'api_key': os.environ['EVAL_API_KEY'],
                                     'temperature': config['temperature'], 'max_tokens': config['max_tokens'],
                                     'timeout': 180, 'num_retries': 1,
                                     'extra_body': {'chat_template_kwargs': {'enable_thinking': config['thinking']}}})
                user = UserSimulator(llm='openai/' + config['user_model'], instructions=str(task.user_scenario),
                                     tools=env.get_user_tools() if env.user_tools is not None else None, llm_args=config.get('user_llm_args') or simulator_args(config['user_model']))
                instrument(agent, 'assistant')
                instrument(user, 'user')
                original = env.get_response
                def get_response(message):
                    start = time.perf_counter()
                    timestamp = datetime.now(timezone.utc).isoformat()
                    response = original(message)
                    call = message.model_dump(mode='json')
                    emit({'kind': 'tool', **call, 'timestamp': timestamp,
                          'offset_seconds': start - started, 'duration_seconds': time.perf_counter() - start,
                          'output': response.content, 'error': response.error,
                          'reference_status': reference_status(call, benchmark.tasks[task_id]['evaluation_criteria']['actions'] or [])})
                    return response
                env.get_response = get_response
                orchestrator = Orchestrator(domain=domain, agent=agent, user=user, environment=env,
                                            task=task, max_steps=config['max_steps'], seed=config['seed'] + trial,
                                            timeout=config['task_timeout_seconds'])
                simulation = run_simulation(orchestrator)
                result['simulation'] = simulation.model_dump(mode='json')
            except Exception as exc:
                result['error'] = safe_error(exc)
            result['duration_seconds'] = time.perf_counter() - started
            atomic_json(output, result)
    (path / 'active.json').unlink(missing_ok=True)


def safe_error(exc):
    text = str(exc)
    for key, value in os.environ.items():
        if value and any(part in key for part in ('KEY', 'TOKEN', 'SECRET', 'PASSWORD')):
            text = text.replace(value, '[redacted]')
    return f'{type(exc).__name__}: {text}'[:2500]


if __name__ == '__main__':
    main(sys.argv[1])
