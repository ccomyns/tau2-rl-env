"""S3 artifacts and job-scoped credentials; no credentials enter job manifests."""
import io
import json
import re
import tarfile
from datetime import datetime, timezone

from dashboard.benchmark import ROOT, PROPERTY_DATA_FILES, PROPERTY_RUNTIME_FILES


def session(env):
    import boto3
    if env.get('EVAL_AWS_ACCESS_KEY_ID') and env.get('EVAL_AWS_SECRET_ACCESS_KEY'):
        return boto3.Session(aws_access_key_id=env['EVAL_AWS_ACCESS_KEY_ID'],
                             aws_secret_access_key=env['EVAL_AWS_SECRET_ACCESS_KEY'],
                             region_name=env.get('AWS_REGION', 'us-east-1'))
    return boto3.Session(profile_name=env.get('AWS_PROFILE') or None,
                         region_name=env.get('AWS_REGION', 'us-east-1'))


def bundle_source(domain='telecom'):
    stream = io.BytesIO()
    roots = ['dashboard', 'tau2-bench/src']
    files = [ROOT / p for p in ['requirements.txt', 'tau2-bench/pyproject.toml',
                              'tau2-bench/README.md', 'tau2-bench/LICENSE'] if (ROOT / p).exists()]
    telecom = ROOT / 'tau2-bench/data/tau2/domains/telecom'
    files.extend(telecom / name for name in (
        'tasks.json', 'split_tasks.json', 'db.toml', 'user_db.toml',
        'main_policy.md', 'tech_support_manual.md'))
    if domain == 'property_mgmt':
        files.extend(ROOT / 'property_management' / name for name in PROPERTY_RUNTIME_FILES + PROPERTY_DATA_FILES)
    # Even text-only participants load the published English runtime pack.
    language = ROOT / 'tau2-bench/data/tau2/multilingual/en'
    files.extend(language / name for name in (
        'pack.yaml', 'airline_metadata_en.json', 'retail_tasks_en.json',
        'retail_metadata_en.json', 'telecom_tasks_en.json', 'telecom_metadata_en.json'))
    for root in roots:
        files.extend(p for p in (ROOT / root).rglob('*') if p.is_file() and not p.is_symlink()
                     and '__pycache__' not in p.parts and p.suffix != '.pyc'
                     and '.git' not in p.parts and p.name != '.DS_Store')
    with tarfile.open(fileobj=stream, mode='w:gz') as archive:
        for p in sorted(files):
            relative = str(p.relative_to(ROOT))
            try:
                data = p.read_bytes()
                info = archive.gettarinfo(str(p), arcname=relative)
                if len(data) != info.size:
                    raise OSError('file contents are incomplete or changed while reading')
                archive.addfile(info, io.BytesIO(data))
            except OSError as exc:
                raise ValueError(f'Cannot package {relative}: {exc}. Make sure the file is fully downloaded locally.') from None
    return stream.getvalue()


class Storage:
    def __init__(self, env):
        for name in ('EVAL_S3_BUCKET', 'EVAL_WORKER_ROLE_ARN', 'EVAL_WATCHDOG_FUNCTION'):
            if not env.get(name):
                raise ValueError(f'Set {name} in .env after deploying terraform/.')
        self.env = env
        self.bucket = env['EVAL_S3_BUCKET']
        self.session = session(env)
        from botocore.config import Config
        self.s3 = self.session.client('s3', config=Config(connect_timeout=10, read_timeout=30,
                                                        retries={'max_attempts': 2}))

    def put(self, job_id, name, value):
        self.s3.put_object(Bucket=self.bucket, Key=f'jobs/{job_id}/{name}',
                           Body=json.dumps(value).encode(), ContentType='application/json')

    def get(self, job_id, name):
        from botocore.exceptions import ClientError
        try:
            response = self.s3.get_object(Bucket=self.bucket, Key=f'jobs/{job_id}/{name}')
            return json.loads(response['Body'].read())
        except ClientError as exc:
            if exc.response['Error']['Code'] in ('NoSuchKey', '404'):
                return None
            raise

    def job_ids(self):
        for page in self.s3.get_paginator('list_objects_v2').paginate(
                Bucket=self.bucket, Prefix='jobs/', Delimiter='/'):
            for item in page.get('CommonPrefixes', []):
                job_id = item['Prefix'].split('/')[1]
                if re.fullmatch('[0-9a-f]{12}', job_id):
                    yield job_id

    def prepare(self, job):
        # Fail before renting hardware when storage or the independent watchdog is unavailable.
        client = self.session.client('lambda')
        response = client.invoke(FunctionName=self.env['EVAL_WATCHDOG_FUNCTION'],
                                 Payload=b'{"check":true}')
        result = json.loads(response['Payload'].read())
        if response.get('FunctionError') or not result.get('ready'):
            raise ValueError('AWS watchdog is not ready. Finish scripts/configure_remote.py first.')
        lifetime = job['config']['job_timeout_seconds'] + 1800
        if lifetime > 43200:
            raise ValueError('Remote jobs must be at most 11 hours to leave time for credential setup and upload.')
        sts = self.session.client('sts')
        identity = sts.get_caller_identity()['Arn']
        if ':assumed-role/' in identity:
            raise ValueError('This AWS profile uses an assumed role/SSO. For this initial remote runner, use a dedicated IAM-user profile locally; AWS limits chained sessions to one hour.')
        credentials = sts.assume_role(RoleArn=self.env['EVAL_WORKER_ROLE_ARN'],
                                     RoleSessionName='tau2-' + job['id'], DurationSeconds=lifetime,
                                     Tags=[{'Key': 'job_id', 'Value': job['id']}])['Credentials']
        key = f"jobs/{job['id']}/source.tar.gz"
        source = bundle_source(job['config'].get('domain', 'telecom'))
        import hashlib
        digest = hashlib.sha256(source).hexdigest()
        self.s3.put_object(Bucket=self.bucket, Key=key, Body=source)
        self.put(job['id'], 'config.json', job['config'])
        import boto3
        worker_s3 = boto3.client('s3', region_name=self.session.region_name,
                                 aws_access_key_id=credentials['AccessKeyId'],
                                 aws_secret_access_key=credentials['SecretAccessKey'],
                                 aws_session_token=credentials['SessionToken'])
        url = worker_s3.generate_presigned_url('get_object', Params={'Bucket': self.bucket, 'Key': key},
                                               ExpiresIn=lifetime)
        return {'AWS_ACCESS_KEY_ID': credentials['AccessKeyId'],
                'AWS_SECRET_ACCESS_KEY': credentials['SecretAccessKey'],
                'AWS_SESSION_TOKEN': credentials['SessionToken'],
                'AWS_DEFAULT_REGION': self.session.region_name,
                'EVAL_S3_BUCKET': self.bucket, 'EVAL_JOB_ID': job['id'],
                'EVAL_SOURCE_URL': url, 'EVAL_SOURCE_SHA256': digest}


def utc_now():
    return datetime.now(timezone.utc).isoformat()
