# Tau Lab — local evaluation dashboard

A local dashboard for evaluating `google/gemma-4-E4B-it` on **all 25 property-management tasks** (or one of their topic splits) or the **40-task telecom test split** in this checkout of τ²-bench. RunPod hosts both Gemma inference and the benchmark evaluator. The pod calls OpenAI for the customer simulator and saves traces/results to private S3 storage. An independent AWS Lambda watchdog terminates the GPU. This first version launches **evaluations**, not RL training jobs.

## Start

AWS artifact storage infrastructure is in [`terraform/`](terraform/README.md). See that guide for the one-time storage, IAM, and cleanup-watchdog setup.

The evaluation virtual environment has been installed in `.venv`. The dashboard uses the project virtual environment (including the AWS SDK) and needs no Node build step:

```bash
./scripts/dashboard.sh
```

- Jobs: <http://127.0.0.1:8765/jobs>
- Benchmark explorer: <http://127.0.0.1:8765/benchmarks>

For a fresh checkout, initialize the submodule and install the evaluator using Python 3.12 or 3.13:

```bash
git submodule update --init --recursive
PYTHON_BIN=python3.13 ./scripts/setup.sh
```

The root `requirements.txt` includes compatibility packages required by this checkout's eager audio imports even in text mode. Upstream benchmark files remain unchanged.

## Configure and launch

Edit the root `.env` using `.env.example` as a guide:

```dotenv
RUNPOD_API_KEY=your_runpod_key
OPENAI_API_KEY=your_openai_key
```

`HF_TOKEN` is optional for public model weights. `VLLM_IMAGE` can override the default `vllm/vllm-openai:v0.34.0`, the version verified with Gemma 4 tool calling. Keep it pinned when comparing repeated experiments. `EVAL_PYTHON` can override the default `.venv/bin/python` path. The OpenAI key, optional Hugging Face token, generated inference key, and temporary job-scoped AWS credentials are sent to RunPod. The RunPod control-plane key stays local and in AWS Secrets Manager for the watchdog. The customer simulator defaults to `gpt-6-luna` through OpenAI from the pod. Select GPT-4.1 in the launch form for legacy comparisons. Luna uses Chat Completions with `reasoning_effort: "none"`, which supports its device tool calls. The selected model and effective settings are saved per job; changing the simulator can affect scores.

Choose a GPU and customer simulator on **LAUNCH A JOB**, then click **Launch Evaluation**. Configuration is checked on launch; any setup error appears beneath the form. Successful launches open a dedicated monitoring page at `/jobs/<job-id>`. The default runs every test task once, at temperature 0, seed 300, thinking disabled, and a 4,096 output-token cap. The one-task and five-task options are explicitly labeled subsets; they follow `split_tasks.json` order. Trials increment the seed. These are custom canonical English telecom RL-split evaluations, not a run of the newer multi-language benchmark release manifest.

A launch provisions **paid GPU compute** and makes paid user-simulator requests. Opening the dashboard does not allocate a GPU. Only one active/uncleaned job can be launched at a time. The launcher verifies AWS access and watchdog readiness, uploads a source bundle (excluding local secrets), and hands the job to RunPod. The local launch request can take a few minutes while packaging/uploading and provisioning.

**Wait for “Remote handoff complete — you can close your laptop” on the monitor page.** After that, closing the browser, stopping the dashboard, or sleeping your laptop does not cancel the evaluation. Reopen the dashboard later to download status and traces from S3. The pod starts an isolated Python evaluator alongside vLLM; the evaluator calls inference over localhost. It uploads snapshots approximately every five seconds. The remote time limit includes startup; final uploads have an additional five-minute watchdog grace period. Maximum selectable runtime is 11 hours so temporary credentials can outlast the job.

The AWS watchdog checks once per minute and terminates completed, cancelled, or expired pods. Completion is published only after final artifacts are saved. Cancellation is requested through S3 and remains effective after the laptop closes. Cleanup can lag completion by about a minute, with additional delay if AWS/RunPod APIs fail; cleanup failures are visible and retried. This is a time limit, not a hard dollar cap. A lost provisioning response is recovered by the unique `tau2-<job-id>` pod name (RunPod Pods Read and Write permissions required). If the monitor reports a cloud sync error, its displayed data is cached.

The runtime image must include the Gemma 4 parser and tool chat template. No paid end-to-end run has been performed by the automated setup; start with the one-task smoke test. Source bundles, final logs, and snapshots live under `s3://<bucket>/jobs/<job-id>/`. Original local jobs remain viewable and retain their original lifecycle behavior.

## What the pages show

**Jobs** has a minimal launch page with the evaluation form and run contract. **PAST JOBS** opens `/jobs/past`; select any job to open its dedicated monitoring page with progress, cancellation, cleanup retries, and JSON export. Open a rollout to inspect:

- Every agent and user turn, raw model response, and requested tool call.
- Executed agent/support and user/device tools, arguments, outputs, UTC start timestamps, offset from rollout start, execution duration, and execution errors.
- Reference-action matches, argument differences, unscored diagnostic calls, missing reference actions, and the benchmark's final-state assertions.
- Per-turn output tokens and tokens/second, plus aggregate agent throughput.

**Scoring:** task pass/fail comes from τ²'s evaluator and each task's reward basis (`ENV_ASSERTION` for these telecom tasks). Tool execution success is not semantic correctness. A tool absent from a minimal golden action list is labeled **unscored**, not automatically wrong. Per-call reference comparisons check requestor, name, and specified arguments; final reference coverage is the upstream evaluator's result, whose matching semantics may differ. No additional LLM judge is invented.

**Speed:** output tokens divided by measured agent request duration, including prompt processing, network latency, and any provider retries. Aggregate throughput is total measured agent output tokens divided by total measured agent request seconds, not an average of individual rates. Simulator time and tool execution time are excluded. This is end-to-end request throughput, **not pure GPU decode throughput or time to first token**. Missing usage stays unknown, not zero.

**Benchmarks** defaults to telecom and shows all three service issue types, all 19 fault types, train/test switching (74/40), search, persona and fault filters, and individual task details. Golden trajectories show the reference tool actions in stored order, plus initialization and success assertions. The source does not supply a full golden conversation transcript. Classifications are parsed from canonical task IDs, including combined faults and persona difficulty.

## Local artifacts and verification

Each `runs/<job-id>/` directory contains `config.json`, `job.json`, rollout `result-*.json` files, live `active.json`, and a worker log. Manifests include selected task IDs, benchmark Git revision, dataset SHA-256, generation settings, user model, and requested serving image. A changed dataset aborts evaluation. Results are excluded from Git. Both the runtime and model image should be pinned for strict cross-run reproducibility; a seed does not guarantee deterministic GPU or API output.

Tests do not allocate GPUs or call paid models:

```bash
.venv/bin/python -m unittest discover -s tests -v
npm ci --ignore-scripts
npm run test:ui
```

The integration test substitutes scripted provider replies while executing the real benchmark orchestrator, telecom tools, and evaluator, including device and support-side writes. Those test rollouts are created in temporary directories and never shown as Gemma results. UI tests use a simulated DOM; they do not substitute for visual browser QA.

Live RunPod/vLLM execution requires credentials and has not been validated by the offline tests. The local preview browser host was unavailable during implementation; HTTP endpoints and DOM interactions were tested.

## Provider references

- [RunPod API v2 overview](https://docs.runpod.io/api-reference-v2/overview)
- [RunPod create-pod schema](https://docs.runpod.io/api-reference-v2/pods/create-a-pod)
- [vLLM's Gemma 4 serving and tool-calling recipe](https://docs.vllm.ai/projects/recipes/en/latest/Google/Gemma4.html)
- [Google Gemma 4 E4B model card](https://huggingface.co/google/gemma-4-E4B-it)

Simulator compatibility: [GPT-6 Luna API documentation](https://developers.openai.com/api/docs/models/gpt-6-luna). The documented model ID is `gpt-6-luna`, not `gpt-6.1-luna`.

### Property management

On **Jobs**, select **Property management / all tasks** to run the full 25-task set once, or pick a
topic split (emergency triage, scheduling, late-fee waivers and so on) for a smaller run. The splits
are defined in [`property_management/split_tasks.json`](property_management/split_tasks.json), and
the task plan is in [`property_management/tasks.md`](property_management/tasks.md).

Gemma plays the support agent, and the selected customer simulator plays the tenant. Each task is
scored by its reward basis: database outcomes or an exact-state environment assertion, the τ²
semantic judge for required information, and, for the confidentiality, consent and deposit tasks,
τ²'s language judge for policy assertions. The monitor shows the conversations, tool calls and
rewards. The pod uploads its final logs and result snapshot to S3 before publishing terminal
status. The scheduled watchdog then deletes the pod; the monitor shows **GPU terminated**
after cleanup syncs.

Offline reference runs of every task, with scripted replies and no paid calls:

```bash
export PYTHONPATH="$PWD/tau2-bench/src${PYTHONPATH:+:$PYTHONPATH}"
export LITELLM_LOCAL_MODEL_COST_MAP=True
.venv/bin/python -m property_management.simulate
```
