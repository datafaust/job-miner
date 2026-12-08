"""Connect personal OneDrive and upload reviewed application documents."""

from datetime import datetime, timezone
import fcntl
import hashlib
import os
from pathlib import Path
import re
import tempfile
from urllib.parse import quote
import uuid

from dotenv import load_dotenv
import requests

from job_miner.paths import PROJECT_DIR

GRAPH = 'https://graph.microsoft.com/v1.0'
SCOPES = ['Files.ReadWrite']
CACHE_PATH = PROJECT_DIR / '.onedrive_token.json'


class GraphError(ValueError):
    def __init__(self, status):
        self.status = status
        super().__init__(f'OneDrive request failed (HTTP {status}). Check access and retry.')


def access_token(*, interactive=True):
    import msal

    load_dotenv(PROJECT_DIR / '.env')
    client_id = os.environ.get('ONEDRIVE_CLIENT_ID', '').strip()
    if not client_id:
        raise ValueError('Set ONEDRIVE_CLIENT_ID in .env first.')
    # Serialize refreshes and atomically persist tokens with owner-only access.
    lock_fd = os.open(str(CACHE_PATH) + '.lock', os.O_CREAT | os.O_RDWR, 0o600)
    with os.fdopen(lock_fd, 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        cache = msal.SerializableTokenCache()
        if CACHE_PATH.exists():
            CACHE_PATH.chmod(0o600)
            cache.deserialize(CACHE_PATH.read_text())
        app = msal.PublicClientApplication(
            client_id, authority='https://login.microsoftonline.com/consumers',
            token_cache=cache,
        )
        accounts = app.get_accounts()
        result = app.acquire_token_silent(SCOPES, account=accounts[0]) if accounts else None
        if not result and not interactive:
            raise ValueError('Reconnect OneDrive from the terminal: python -m job_miner.cli.onedrive connect')
        if not result:
            flow = app.initiate_device_flow(scopes=SCOPES)
            if 'user_code' not in flow:
                raise ValueError('Could not start Microsoft sign-in. Check the client ID and enable public client flows.')
            print(flow['message'], flush=True)
            result = app.acquire_token_by_device_flow(flow)
        if cache.has_state_changed:
            fd, name = tempfile.mkstemp(prefix='.onedrive_token.', dir=PROJECT_DIR)
            try:
                with os.fdopen(fd, 'w') as stream:
                    stream.write(cache.serialize())
                os.replace(name, CACHE_PATH)
            finally:
                if os.path.exists(name):
                    os.unlink(name)
        if 'access_token' not in result:
            raise ValueError('Microsoft sign-in failed. Check that personal accounts and public client flows are enabled, then retry.')
        return result['access_token']


def graph(session, method, path, *, missing_ok=False, **kwargs):
    response = session.request(method, GRAPH + path, timeout=60, **kwargs)
    if missing_ok and response.status_code == 404:
        return None
    if not response.ok:
        # Do not print provider response bodies, credentials, or request headers.
        raise GraphError(response.status_code)
    return response.json()


def folder_name(company, position):
    parts = []
    for value in (company, position):
        value = re.sub(r'[\x00-\x1f"*:<>?/\\|]', '-', value).strip(' .')
        if not value:
            raise ValueError('Company and position must contain a usable folder name.')
        parts.append(value[:100].rstrip(' .'))
    return ' - '.join(parts)


def parent_folder(session):
    parent = graph(session, 'GET', '/me/drive/root:/resumes_2026', missing_ok=True)
    if parent is None or 'folder' not in parent:
        raise ValueError('Could not find the resumes_2026 folder at the root of this OneDrive. No files uploaded.')
    return parent


def job_folder_name(company, title, job_id):
    """Use available metadata and distinguish jobs whose metadata is incomplete."""
    company = (company or '').strip()
    title = (title or '').strip()
    if title == 'Untitled posting':
        title = ''
    fallback = 'Job ' + hashlib.sha256(job_id.encode()).hexdigest()[:12]
    if company and title:
        return folder_name(company, title)
    return folder_name(company or title or 'Application', fallback)


def ensure_folder(session, parent, name):
    parent_id = quote(parent['id'], safe='')
    path = f'/me/drive/items/{parent_id}:/{quote(name, safe="")}'
    folder = graph(session, 'GET', path, missing_ok=True)
    if folder is None:
        try:
            folder = graph(session, 'POST', f'/me/drive/items/{parent_id}/children', json={
                'name': name, 'folder': {}, '@microsoft.graph.conflictBehavior': 'fail',
            })
        except GraphError as error:
            if error.status != 409:
                raise
            folder = graph(session, 'GET', path)
    if 'folder' not in folder:
        raise ValueError('An existing file has the intended job folder name.')
    return folder


def upload_document(session, folder, filename, content):
    """Upload an immutable named version; refuse to replace an existing file."""
    path = f'/me/drive/items/{quote(folder["id"], safe="")}:/{quote(filename, safe="")}:/content'
    return graph(session, 'PUT', path, data=content,
                 headers={'Content-Type': 'application/octet-stream'},
                 params={'@microsoft.graph.conflictBehavior': 'fail'})


def upload(session, parent, company, position, resume, cover_letter):
    name = folder_name(company, position)
    parent_id = quote(parent['id'], safe='')
    folder = graph(session, 'GET', f'/me/drive/items/{parent_id}:/{quote(name, safe="")}', missing_ok=True)
    if folder is None:
        folder = graph(session, 'POST', f'/me/drive/items/{parent_id}/children', json={
            'name': name, 'folder': {}, '@microsoft.graph.conflictBehavior': 'fail',
        })
    if 'folder' not in folder:
        raise ValueError('An existing file has the intended job folder name.')
    print('Destination:', folder['webUrl'], flush=True)
    # Each explicit save gets a version so previous documents remain available.
    version = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ') + '-' + uuid.uuid4().hex[:8]
    for label, source in [('Resume', resume), ('Cover Letter', cover_letter)]:
        filename = f'{label} - {version}{source.suffix.lower()}'
        path = f'/me/drive/items/{quote(folder["id"], safe="")}:/{quote(filename, safe="")}:/content'
        with source.open('rb') as stream:
            graph(session, 'PUT', path, data=stream, headers={'Content-Type': 'application/octet-stream'},
                  params={'@microsoft.graph.conflictBehavior': 'fail'})
        print('Uploaded:', filename, flush=True)
