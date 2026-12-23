"""Frontend tests: Node static/proxy server (`frontend/server.js`).

Spins up the real Node server on a free port:
  * against the live backend (API_URL=http://127.0.0.1:8000) to verify static
    serving and the `/api` reverse proxy end-to-end;
  * against a dead API port to verify the 502 error envelope while static files
    keep working.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest
from eth_account import Account

from helpers import API_URL, FRONTEND_DIR

pytestmark = pytest.mark.frontend

FRONTEND_PATH = Path(FRONTEND_DIR)
PUBLIC_DIR = FRONTEND_PATH / 'public'
NODE = shutil.which('node')

STATIC_TYPES = {
    'index.html': 'text/html',
    'style.css': 'text/css',
    'api.js': 'text/javascript',
    'app.js': 'text/javascript',
    'demo.js': 'text/javascript',
    'scene.js': 'text/javascript',
    'wind.js': 'text/javascript',
    'bridge.jpg': 'image/jpeg',
    'crane.jpg': 'image/jpeg',
    'gate.jpg': 'image/jpeg',
    'pagoda.jpg': 'image/jpeg',
    'ronin.jpg': 'image/jpeg',
    'sun.jpg': 'image/jpeg',
    'katana.svg': 'image/svg+xml',
    'seal.svg': 'image/svg+xml',
}


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


@contextmanager
def run_frontend_server(api_url: str):
    if not NODE:
        pytest.fail('node executable not found in PATH; frontend tests need Node.js >= 20')
    port = _free_port()
    env = os.environ.copy()
    env.update({'PORT': str(port), 'COLLAB_HOST': '127.0.0.1', 'API_URL': api_url})
    process = subprocess.Popen(
        [NODE, 'server.js'],
        cwd=str(FRONTEND_DIR),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding='utf-8',
        errors='replace',
    )
    base = f'http://127.0.0.1:{port}'
    try:
        deadline = time.monotonic() + 15
        while True:
            if process.poll() is not None:
                output = process.stdout.read() if process.stdout else ''
                pytest.fail(f'frontend server exited early (code {process.returncode}): {output}')
            try:
                probe = httpx.get(base + '/', timeout=1.0)
                if probe.status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            if time.monotonic() > deadline:
                pytest.fail(f'frontend server did not start on {base}')
            time.sleep(0.1)
        yield base
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        if process.stdout:
            process.stdout.close()


@pytest.fixture(scope='module')
def live_frontend(api):
    """Frontend server proxying to the real backend (depends on the `api` fixture)."""
    with run_frontend_server(API_URL) as base:
        yield base


@pytest.fixture(scope='module')
def dead_api_frontend():
    """Frontend server whose upstream API port is closed."""
    dead_port = _free_port()
    with run_frontend_server(f'http://127.0.0.1:{dead_port}') as base:
        yield base


# ---------------------------------------------------------------------------
# Static files & path safety
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(('url', 'filename'), [
    ('/', 'index.html'),
    ('/index.html', 'index.html'),
    ('/?utm=1', 'index.html'),
    ('/index.html?v=2', 'index.html'),
    ('/style.css', 'style.css'),
    ('/style.css?cache=1', 'style.css'),
    ('/api.js', 'api.js'),
    ('/app.js', 'app.js'),
    ('/demo.js', 'demo.js'),
    ('/scene.js', 'scene.js'),
    ('/wind.js', 'wind.js'),
    ('/bridge.jpg', 'bridge.jpg'),
    ('/crane.jpg', 'crane.jpg'),
    ('/gate.jpg', 'gate.jpg'),
    ('/pagoda.jpg', 'pagoda.jpg'),
    ('/ronin.jpg', 'ronin.jpg'),
    ('/sun.jpg', 'sun.jpg'),
    ('/katana.svg', 'katana.svg'),
    ('/seal.svg', 'seal.svg'),
])
def test_static_files_are_served(live_frontend, url, filename):
    response = httpx.get(live_frontend + url, timeout=10)
    assert response.status_code == 200
    assert response.headers['content-type'].startswith(STATIC_TYPES[filename])
    assert response.headers.get('x-content-type-options') == 'nosniff'
    assert response.content == (PUBLIC_DIR / filename).read_bytes()
    assert 'cache-control' not in {key.lower() for key in response.headers}


def test_root_serves_the_html_shell(live_frontend):
    response = httpx.get(live_frontend + '/', timeout=10)
    assert response.status_code == 200
    assert response.headers['content-type'].startswith('text/html')
    assert b'<html' in response.content.lower()
    assert b'<script type="module" src="app.js"></script>' in response.content
    assert b'<script type="module" src="scene.js"></script>' in response.content
    assert response.content == (PUBLIC_DIR / 'index.html').read_bytes()


@pytest.mark.parametrize('path', [
    '/nope.html',
    '/missing.js',
    '/missing.css',
    '/package.json',
    '/server.js',
    '/README.md',
    '/public/index.html',
    '/foo/bar.js',
    '/foo',
    '/api',
    '/api/',
    '/api/..%2fpackage.json',
    '/%2e%2e/package.json',
    '/..%2fpackage.json',
    '/%2e%2e%2fpackage.json',
    '/..%5cpackage.json',
    '/index.html%00.js',
    '/index.html/extra',
    '/.env',
    '/.gitignore',
])
def test_unknown_or_unsafe_paths_return_404(live_frontend, path):
    response = httpx.request('GET', live_frontend + path, timeout=10)
    assert response.status_code == 404, f'{path}: {response.status_code} {response.text[:200]}'
    if not path.startswith('/api/'):
        # Static misses are empty; /api/* misses are the backend's JSON 404.
        assert response.content == b''
    assert b'package.json' not in response.content
    assert b'server.js' not in response.content


def test_static_server_does_not_expose_directories(live_frontend):
    # `/` maps to index.html; directory listings or dotfiles must not leak.
    for path in ('/public', '/public/', '/public%2findex.html'):
        response = httpx.get(live_frontend + path, timeout=10)
        assert response.status_code == 404, path
    # URL normalisation collapses these to `/`, which only serves index.html.
    for path in ('/.', '/%2e', '/..'):
        response = httpx.get(live_frontend + path, timeout=10)
        assert response.status_code == 200, path
        assert response.content == (PUBLIC_DIR / 'index.html').read_bytes()


# ---------------------------------------------------------------------------
# /api proxy against the real backend
# ---------------------------------------------------------------------------

def test_api_proxy_serves_live_health_info_price_and_tasks(live_frontend, api):
    health = httpx.get(live_frontend + '/api/health', timeout=10)
    assert health.status_code == 200
    assert health.headers['content-type'].startswith('application/json')
    assert health.headers.get('cache-control') == 'no-store'
    assert health.json() == {'status': 'ok'}
    assert health.json() == api.get('/api/health').json()

    info = httpx.get(live_frontend + '/api/info', timeout=10)
    assert info.status_code == 200
    assert info.headers.get('cache-control') == 'no-store'
    assert info.json() == api.get('/api/info').json()

    price = httpx.get(live_frontend + '/api/tokens/price', timeout=10)
    assert price.status_code == 200
    assert price.json() == api.get('/api/tokens/price').json()

    # Query string must be forwarded verbatim.
    proxied = httpx.get(live_frontend + '/api/tasks?limit=2&offset=0', timeout=10)
    assert proxied.status_code == 200
    direct = api.get('/api/tasks', params={'limit': 2, 'offset': 0})
    assert proxied.json() == direct.json()
    assert isinstance(proxied.json(), list) and len(proxied.json()) <= 2

    # Validation errors from query params are forwarded with their status.
    invalid = httpx.get(live_frontend + '/api/tasks?limit=0', timeout=10)
    assert invalid.status_code == 422
    assert invalid.headers['content-type'].startswith('application/json')
    assert invalid.headers.get('cache-control') == 'no-store'
    assert invalid.json() == api.get('/api/tasks', params={'limit': 0}).json()


def test_api_proxy_forwards_headers_body_and_errors(live_frontend, api, new_user):
    wallet = Account.create().address.lower()
    username = 'proxy_' + os.urandom(5).hex()
    password = 'proxy-pass-123'

    # POST JSON body through the proxy.
    registered = httpx.post(
        live_frontend + '/api/auth/register',
        json={'username': username, 'password': password, 'wallet_address': wallet},
        timeout=10,
    )
    assert registered.status_code == 201, registered.text
    assert registered.headers.get('cache-control') == 'no-store'
    data = registered.json()
    assert data['username'] == username
    assert data['wallet_address'] == wallet
    token = data['api_token']

    # GET with X-API-Token reaches the backend and the response is relayed.
    me = httpx.get(
        live_frontend + '/api/users/me',
        headers={'X-API-Token': token},
        timeout=10,
    )
    assert me.status_code == 200, me.text
    profile = me.json()
    assert profile['username'] == username
    assert profile['wallet_address'] == wallet
    assert profile['balance'] == '0'
    assert profile['is_arbiter'] is False

    # Without / with a bad token the backend 403 error is relayed untouched.
    missing_token = httpx.get(live_frontend + '/api/users/me', timeout=10)
    assert missing_token.status_code == 403
    assert missing_token.headers['content-type'].startswith('application/json')
    assert missing_token.headers.get('cache-control') == 'no-store'
    assert missing_token.json() == {
        'error': 'invalid or missing API token',
        'type': 'ForbiddenError',
    }
    bad_token = httpx.get(
        live_frontend + '/api/users/me',
        headers={'X-API-Token': 'definitely-not-a-token'},
        timeout=10,
    )
    assert bad_token.status_code == 403
    assert bad_token.json() == missing_token.json()
    assert bad_token.json() == api.get('/api/users/me', token='definitely-not-a-token').json()

    # Login through the proxy forwards the JSON body and rotates the token.
    login = httpx.post(
        live_frontend + '/api/auth/login',
        json={'username': username, 'password': password},
        timeout=10,
    )
    assert login.status_code == 200
    new_token = login.json()['api_token']
    assert new_token != token
    stale = httpx.get(
        live_frontend + '/api/users/me',
        headers={'X-API-Token': token},
        timeout=10,
    )
    assert stale.status_code == 403

    # Invalid payload keeps the 422 validation error shape.
    bad_register = httpx.post(
        live_frontend + '/api/auth/register',
        json={'username': 'ab', 'password': '1', 'wallet_address': '0x123'},
        timeout=10,
    )
    assert bad_register.status_code == 422
    assert bad_register.json()['detail'][0]['loc'] == ['body', 'username']
    assert bad_register.json() == api.post(
        '/api/auth/register',
        body={'username': 'ab', 'password': '1', 'wallet_address': '0x123'},
    ).json()

    # A backend 404 is relayed with the JSON error body.
    missing_task = httpx.get(live_frontend + '/api/tasks/999999999', timeout=10)
    assert missing_task.status_code == 404
    assert missing_task.headers.get('cache-control') == 'no-store'
    assert missing_task.json() == {'error': 'task 999999999 not found', 'type': 'NotFoundError'}

    # Unmatched /api route on the backend.
    unknown_api = httpx.get(live_frontend + '/api/does-not-exist', timeout=10)
    assert unknown_api.status_code == 404
    assert unknown_api.json() == {'detail': 'Not Found'}

    # POST /api/tokens/buy with header + body forwarded: a funded user gets an unsigned tx.
    user = new_user('proxybuy')
    buy = httpx.post(
        live_frontend + '/api/tokens/buy',
        headers={'X-API-Token': user.api_token},
        json={'eth_amount': '0.01'},
        timeout=60,
    )
    assert buy.status_code == 200, buy.text
    buy_payload = buy.json()
    assert buy_payload['requires_signature'] is True
    assert buy_payload['tokens_to_receive'] == '100'
    assert buy_payload['current_balance'] == '0'
    assert buy_payload['transaction']['from'] == user.wallet_address
    token_address = api.get('/api/info').json()['contracts']['token']
    assert buy_payload['transaction']['to'] == token_address
    assert buy_payload['transaction']['value'] == str(10 ** 16)

    # Malformed JSON posted through the proxy is rejected by the backend.
    malformed = httpx.post(
        live_frontend + '/api/auth/login',
        content=b'{not-json',
        headers={'Content-Type': 'application/json'},
        timeout=10,
    )
    assert malformed.status_code == 422
    assert malformed.headers['content-type'].startswith('application/json')


def test_api_proxy_handles_delete_and_unknown_methods(live_frontend, api):
    # Methods are forwarded as-is: DELETE /api/tasks/1 is a backend 405.
    response = httpx.request('DELETE', live_frontend + '/api/tasks/1', timeout=10)
    assert response.status_code == 405
    assert response.json() == {'detail': 'Method Not Allowed'}


# ---------------------------------------------------------------------------
# Backend unreachable -> 502, static continues to work
# ---------------------------------------------------------------------------

def test_api_proxy_returns_502_when_backend_is_down(dead_api_frontend):
    response = httpx.get(dead_api_frontend + '/api/health', timeout=15)
    assert response.status_code == 502
    assert response.headers['content-type'].startswith('application/json')
    assert response.json() == {'error': 'Нет связи с API. Проверьте запуск бэкенда.'}

    post = httpx.post(
        dead_api_frontend + '/api/tasks/confirm',
        json={'tx_hash': '0x' + 'a' * 64},
        timeout=15,
    )
    assert post.status_code == 502
    assert post.json() == {'error': 'Нет связи с API. Проверьте запуск бэкенда.'}

    # Static assets still work and unknown files still 404.
    index = httpx.get(dead_api_frontend + '/', timeout=10)
    assert index.status_code == 200
    assert index.content == (PUBLIC_DIR / 'index.html').read_bytes()
    css = httpx.get(dead_api_frontend + '/style.css', timeout=10)
    assert css.status_code == 200
    assert css.content == (PUBLIC_DIR / 'style.css').read_bytes()
    missing = httpx.get(dead_api_frontend + '/nope.html', timeout=10)
    assert missing.status_code == 404
