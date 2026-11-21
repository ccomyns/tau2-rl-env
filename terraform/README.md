# Remote RunPod evaluation infrastructure

All infrastructure code lives in this folder. It creates private S3 storage, a job-scoped worker role, an optional dedicated local launcher IAM user, and an AWS Lambda watchdog scheduled every minute. Secrets Manager holds the RunPod key used by the watchdog. Terraform does not launch GPUs.

## One-time setup

From the repository root, using your provisioning AWS profile:

```bash
export AWS_PROFILE=research-admin
cp terraform/terraform.tfvars.example terraform/terraform.tfvars
# Edit terraform.tfvars: region, prefix, existing IAM principal ARN.
# For an SSO provisioning profile, set create_launcher_user = true.
terraform -chdir=terraform init
terraform -chdir=terraform plan -out=remote.tfplan
terraform -chdir=terraform apply remote.tfplan
.venv/bin/python scripts/configure_remote.py --profile research-admin
```

The configuration helper copies RUNPOD_API_KEY from the existing `.env` directly to Secrets Manager. Give that RunPod key **Pods Read and Write** permissions: Read is used to recover a lost provisioning response by pod name. The helper creates a dedicated launcher access key only if needed, saves it with private permissions in `.env`, and writes the bucket/role/watchdog settings there. It does not print keys or put them into Terraform state. If a key already exists but is missing locally, explicitly restore or rotate it in IAM; the script will not create duplicates.

For `create_launcher_user = false`, attach the output launcher policy to the existing IAM identity yourself. Set AWS_PROFILE locally to that IAM-user profile. This initial runtime rejects SSO/assumed-role launcher credentials because AWS role chaining permits only one hour; the dedicated local IAM user can issue temporary worker credentials for up to 12 hours. Only the temporary credentials go to RunPod. Workers cannot refresh credentials; the launch form caps runtime at 11 hours and reserves extra time for setup/final upload.

## Launch and reconnect

Restart `./scripts/dashboard.sh`, choose a one-task smoke evaluation, and click Launch Evaluation. Keep the laptop open until the monitor reports **Remote handoff complete**. Then the pod runs independently. Reopen the dashboard later to retrieve S3 results. Clicking Cancel writes a durable cancellation request; both the supervisor and cloud watchdog observe it.

The pod uses its CPU for tau2 and its GPU for vLLM. Python dependencies are installed in an isolated environment at startup so they do not overwrite vLLM's dependencies. The source archive includes only application/benchmark code and telecom data; it excludes `.env`, AWS credentials, `.git`, and local runs. Job snapshots contain traces, per-tool timing, scores, and throughput, and are uploaded every five seconds. Final log uploads precede the terminal snapshot.

## Safety, permissions, and charges

- S3 blocks public access, disables ACLs, requires HTTPS, and enables AES-256 encryption. Objects do not expire automatically; versioning is off. Terraform prevents bucket deletion and does not force-empty it.
- The worker role is limited by the `job_id` session tag to `jobs/<job_id>/*`, with object read/write only. The launcher validates job IDs. Its long-lived local key can read/write jobs and request worker sessions, but cannot manage cloud infrastructure.
- The watchdog reads job metadata, retrieves its RunPod key from Secrets Manager, and requests GPU deletion after completion, cancellation, or deadline. It can recover an ambiguous launch response by exact pod name. It never launches compute.
- The watchdog deadline includes a five-minute final-upload grace period. API outages can delay termination; this is not a hard dollar cap. Check the monitor's cleanup errors or RunPod console if needed.
- S3, Secrets Manager, Lambda, EventBridge, and log storage can incur charges independently of RunPod credits. There is no always-running AWS VM. Logs expire after 14 days; evaluation artifacts remain until explicitly deleted.
- Local Terraform state and variables are ignored by Git; back up state privately. Commit `.terraform.lock.hcl`. Credentials are managed outside Terraform state.

## Validation

```bash
terraform -chdir=terraform fmt -check
terraform -chdir=terraform validate
.venv/bin/python -m unittest discover -s tests -v
```

Tests use mocked providers and do not rent GPUs. A real one-task smoke run is still needed to verify your selected image, GPU capacity, model access, and paid provider accounts together.

References: [AWS session tags](https://docs.aws.amazon.com/IAM/latest/UserGuide/id_session-tags.html), [STS duration limits](https://docs.aws.amazon.com/STS/latest/APIReference/API_AssumeRole.html), [RunPod pod creation](https://docs.runpod.io/api-reference-v2/pods/create-a-pod).
