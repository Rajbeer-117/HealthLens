"""Shared test set-up for the final-demo tests (used by every member's test file).
Each test gets its own empty database in a temporary folder, so the real users.sqlite3 is never touched."""
import io
import os
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ['HEALTHLENS_LLM_PROVIDER'] = 'offline'
os.environ['HEALTHLENS_SECRET_KEY'] = os.environ.get('HEALTHLENS_SECRET_KEY') or 'test-secret'

import app as app_module  # noqa: E402
from healthlens import llm  # noqa: E402

PASSWORD = 'HealthLens@Test123'
PDF = b'%PDF-1.4\n1 0 obj<<>>endobj\n%%EOF\n'


def workbook_bytes(pid='PC0101'):
    with zipfile.ZipFile(ROOT / 'patient_data.zip') as z:
        return z.read(next(n for n in z.namelist() if n.endswith(f'/{pid}.xlsx')))


@pytest.fixture(autouse=True)
def fresh_analysis_cache():
    app_module._analysis_cache.clear()                  # no analysis or risk score carried over from another test
    yield


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, 'DB', tmp_path / 'users.sqlite3')
    monkeypatch.setattr(app_module, 'UPLOADS', tmp_path / 'uploads')
    app_module.app.config['TESTING'] = True
    app_module._analysis_cache.clear()
    llm._cache.clear()
    return tmp_path


def register(c, name='tester', password=PASSWORD, confirm=None):
    return c.post('/register', data={'username': name, 'email': f'{name}@example.com', 'password': password,
                                     'confirm': password if confirm is None else confirm}, follow_redirects=True)


def login(c, name='tester', password=PASSWORD):
    return c.post('/login', data={'identity': name, 'password': password})


def new_browser(name='tester', make_account=False):
    """A fresh test client = a different browser or computer, with no cookies."""
    c = app_module.app.test_client()
    if make_account:
        assert 'Account created' in register(c, name).get_data(as_text=True)
    assert login(c, name).status_code == 302
    return c


def csrf(c):
    c.get('/documents')
    with c.session_transaction() as s:
        return s['upload_csrf']


def upload(c, files):
    data = {'csrf': csrf(c), 'files': [(io.BytesIO(raw), name) for name, raw in files]}
    return c.post('/documents/upload', data=data, content_type='multipart/form-data', follow_redirects=True)


def rows(sql, *args):
    with app_module.db() as conn:                                            # creates the tables if nothing has yet
        return conn.execute(sql, args).fetchall()


def columns(table):
    """Column names of a table."""
    return {r[1] for r in rows(f'PRAGMA table_info({table})')}


def make_admin(name):
    with app_module.db() as conn:
        conn.execute("INSERT INTO team_admins(user_id, granted_at) SELECT id, '2026-11-13' FROM users WHERE username=? ON CONFLICT(user_id) DO NOTHING", (name,))


def uid(name):
    return rows('SELECT id FROM users WHERE username=?', name)[0]['id']


def team_names():
    return sorted(r['username'] for r in rows('SELECT u.username FROM team_admins t JOIN users u ON u.id=t.user_id'))


def team_post(c, name, action, password=PASSWORD, token=None):
    return c.post('/admin/team', data={'csrf': csrf(c) if token is None else token, 'action': action,
                                       'user_id': uid(name), 'password': password}, follow_redirects=True)


def record_key(c):
    """The signed-in patient's record key (internal; set by the account, never by a document)."""
    pats = c.get('/api/patients').get_json()['patients']
    assert len(pats) == 1, pats
    return pats[0]
