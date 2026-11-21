"""Configure deployed infrastructure without exposing secret values or storing them in state."""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from dashboard.jobs import load_env


def main():
    import boto3
    parser = argparse.ArgumentParser()
    parser.add_argument('--profile', required=True, help='Provisioning profile (SSO is fine).')
    args = parser.parse_args()
    outputs = json.loads(subprocess.check_output(['terraform', '-chdir='+str(ROOT / 'terraform'), 'output', '-json']))
    values = {name: entry['value'] for name, entry in outputs.items()}
    env = load_env()
    if not env.get('RUNPOD_API_KEY'):
        raise SystemExit('Set RUNPOD_API_KEY in .env first.')
    session = boto3.Session(profile_name=args.profile, region_name=values['aws_region'])
    # Secret value goes directly from local memory to Secrets Manager, never CLI arguments/state.
    session.client('secretsmanager').put_secret_value(SecretId=values['runpod_secret_arn'], SecretString=env['RUNPOD_API_KEY'])
    additions = {'AWS_REGION': values['aws_region'], 'EVAL_S3_BUCKET': values['bucket_name'],
                 'EVAL_WORKER_ROLE_ARN': values['worker_role_arn'],
                 'EVAL_WATCHDOG_FUNCTION': values['watchdog_function']}
    user = values.get('launcher_user_name')
    if user and not env.get('EVAL_AWS_ACCESS_KEY_ID'):
        iam = session.client('iam')
        if iam.list_access_keys(UserName=user)['AccessKeyMetadata']:
            raise SystemExit('Launcher already has a key. Configure its existing key locally or explicitly rotate it in IAM; no duplicate key created.')
        key = iam.create_access_key(UserName=user)['AccessKey']
        additions.update(EVAL_AWS_ACCESS_KEY_ID=key['AccessKeyId'], EVAL_AWS_SECRET_ACCESS_KEY=key['SecretAccessKey'])
    file = ROOT / '.env'
    lines = file.read_text().splitlines() if file.exists() else []
    lines = [line for line in lines if line.split('=', 1)[0].strip() not in additions]
    lines.extend(name+'='+value for name, value in additions.items())
    # Create with private permissions before writing any credentials.
    descriptor = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(descriptor, 0o600)
    with os.fdopen(descriptor, 'w') as handle:
        handle.write('\n'.join(lines)+'\n')
    print('Configured S3, the watchdog, and local launcher credentials in .env. No GPU launched.')


if __name__ == '__main__':
    main()
