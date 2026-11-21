"""Independent RunPod cleanup. Invoked every minute by EventBridge."""
import json
import os
import re
import time
from datetime import datetime, timezone
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import boto3

TERMINAL = {'completed', 'completed_with_errors', 'failed', 'cancelled'}


def handler(event, context):
    s3 = boto3.client('s3')
    bucket = os.environ['BUCKET']
    key = boto3.client('secretsmanager').get_secret_value(SecretId=os.environ['RUNPOD_SECRET_ARN'])['SecretString']
    if not key:
        raise ValueError('RunPod secret is empty')
    if event.get('check'):
        return {'ready': True}

    def get(path):
        try:
            return json.loads(s3.get_object(Bucket=bucket, Key=path)['Body'].read())
        except s3.exceptions.NoSuchKey:
            return None

    def save(path, value):
        s3.put_object(Bucket=bucket, Key=path, Body=json.dumps(value).encode(), ContentType='application/json')

    def provider(method, path):
        request = Request('https://api.runpod.io/v2'+path, method=method,
                          headers={'Authorization': 'Bearer '+key})
        try:
            with urlopen(request, timeout=15) as response:
                raw = response.read()
                return json.loads(raw) if raw else {}
        except HTTPError as exc:
            if exc.code == 404 and method == 'DELETE':
                return {}
            raise RuntimeError(f'RunPod {method} failed: HTTP {exc.code}') from None

    checked = 0
    for page in s3.get_paginator('list_objects_v2').paginate(Bucket=bucket, Prefix='jobs/', Delimiter='/'):
        for entry in page.get('CommonPrefixes', []):
            prefix = entry['Prefix']
            if not re.fullmatch(r'jobs/[0-9a-f]{12}/', prefix):
                continue
            control = get(prefix+'control.json')
            if not control or control.get('pod_terminated'):
                continue
            snapshot = get(prefix+'status.json') or {}
            control['cancel_requested'] = (get(prefix+'cancel.json') or {}).get('requested', False)
            expired = time.time() >= control['deadline_epoch']
            if not snapshot and time.time() >= control.get('startup_deadline_epoch', control['deadline_epoch']):
                expired = True
            if not (expired or control.get('cancel_requested') or snapshot.get('status') in TERMINAL):
                continue
            if not control.get('pod_id'):
                # Recover a lost create response without trusting an arbitrary pod ID.
                from urllib.parse import quote
                cursor = None
                matches = []
                while True:
                    page = provider('GET', '/pods' + ('?cursor='+quote(cursor) if cursor else ''))
                    matches.extend(p for p in page.get('pods', []) if p.get('name') == 'tau2-'+control['id'])
                    cursor = page.get('pagination', {}).get('nextCursor')
                    if not cursor:
                        break
                if len(matches) != 1:
                    control['cleanup_error'] = 'Could not uniquely recover the pod by job name; check RunPod.'
                    save(prefix+'control.json', control)
                    continue
                control['pod_id'] = matches[0]['id']
            try:
                provider('DELETE', '/pods/'+control['pod_id'])
                control.update(pod_terminated=True, cleanup_error=None, terminated_at=datetime.now(timezone.utc).isoformat())
                if snapshot.get('status') not in TERMINAL:
                    snapshot.update(status='cancelled' if control.get('cancel_requested') else 'failed',
                                    error='Cancelled by user.' if control.get('cancel_requested') else 'Remote deadline reached; latest uploaded partial results preserved.',
                                    finished_at=control['terminated_at'])
                    save(prefix+'status.json', snapshot)
            except Exception:
                control['cleanup_error'] = 'RunPod termination failed; watchdog will retry in one minute.'
            save(prefix+'control.json', control)
            checked += 1
    return {'checked': checked}
