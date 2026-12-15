"""Bounded, profile-local evidence of native child LLM execution.

This is not the Hermes delegation ledger and never edits native route state.
Only fixed metadata fields are recorded; no prompts, responses, URLs, headers,
credentials, errors, or request/response objects are retained.
"""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import closing
import re
import sqlite3
import stat
import time

MAX_ATTEMPTS = 4096
MAX_READ = 100
_FILE = 'subagent-speed-v1.sqlite3'
_TIERS = frozenset({'auto', 'default', 'flex', 'priority', 'scale', 'ultrafast', 'normal'})
_TOKEN = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/@+\[\]-]{0,159}\Z')

_COLUMNS = (
    'parent_session_id', 'child_session_id', 'subagent_id', 'turn_id', 'api_request_id',
    'provider', 'model', 'request_model', 'api_mode', 'parent_speed_mode', 'requested_service_tier',
    'request_tier_field', 'plugin_tier', 'request_reason', 'provider_served_tier',
    'outcome', 'fallback_activated',
)
_CREATE = '''CREATE TABLE IF NOT EXISTS attempts (
    id INTEGER PRIMARY KEY, observed_at REAL NOT NULL,
    parent_session_id TEXT, child_session_id TEXT NOT NULL, subagent_id TEXT,
    turn_id TEXT, api_request_id TEXT NOT NULL, provider TEXT, model TEXT, request_model TEXT, api_mode TEXT,
    parent_speed_mode TEXT, requested_service_tier TEXT, request_tier_field TEXT,
    plugin_tier TEXT, request_reason TEXT, provider_served_tier TEXT, outcome TEXT NOT NULL,
    fallback_activated INTEGER
)'''


def token(value):
    return value if type(value) is str and _TOKEN.fullmatch(value) and '://' not in value else None


def _tier(value):
    return value if type(value) is str and value in _TIERS else None


def request_speed(request):
    """Read the effective OpenAI SDK fields (extra_body wins by field)."""
    if not isinstance(request, Mapping):
        return None, None, None
    extra = request.get('extra_body')
    if extra is not None and not isinstance(extra, Mapping):
        return None, None, None
    extra = extra or {}
    model = token(extra.get('model', request.get('model')))
    if 'service_tier' in extra or 'service_tier' in request:
        return _tier(extra.get('service_tier', request.get('service_tier'))), 'service_tier', model
    if 'speed' in extra or 'speed' in request:
        value = extra.get('speed', request.get('speed'))
        return value if type(value) is str and value in ('fast', 'standard') else None, 'speed', model
    return None, 'omitted', model


def served_speed(response, *, provider, api_mode):
    """Use explicit provider metadata, never default/requested tier or timing."""
    value = response.get if isinstance(response, Mapping) else lambda key: getattr(response, key, None)
    tier = _tier(value('service_tier'))
    if tier is not None:
        return tier
    if provider == 'anthropic' and api_mode == 'anthropic_messages':
        usage = value('usage')
        speed = usage.get('speed') if isinstance(usage, Mapping) else getattr(usage, 'speed', None)
        if type(speed) is str and speed in ('fast', 'standard'):
            return speed
    return None


def _check_path(path):
    try:
        st = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(st.st_mode) or getattr(st, 'st_file_attributes', 0) & 0x400:
        raise ValueError('linked speed evidence path')
    return st


def _path(home, *, write):
    if home.resolve(strict=True) != home or not _check_path(home):
        raise ValueError('invalid speed evidence home')
    parent = home
    for name in ('plugin-data', 'model-router'):
        parent = parent / name
        if write:
            parent.mkdir(mode=0o700, exist_ok=True)
        info = _check_path(parent)
        if info is None:
            return None
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError('invalid speed evidence directory')
    path = parent / _FILE
    # Rollback journal is SQLite-owned; never follow a substituted sidecar.
    for part in (path, *(path.with_name(path.name + s) for s in ('-journal', '-wal', '-shm'))):
        info = _check_path(part)
        if info is not None and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
            raise ValueError('invalid speed evidence file')
    return path if write or path.is_file() else None


def record(home, row):
    path = _path(home, write=True)
    columns = ', '.join(_COLUMNS)
    placeholders = ', '.join('?' for _ in range(len(_COLUMNS) + 1))
    with closing(sqlite3.connect(path, timeout=.05)) as db, db:
        db.execute('PRAGMA trusted_schema=OFF')
        db.execute(_CREATE)
        db.execute(f'INSERT INTO attempts (observed_at, {columns}) VALUES ({placeholders})',
                   [time.time(), *(row.get(col) for col in _COLUMNS)])
        db.execute('DELETE FROM attempts WHERE id <= (SELECT id FROM attempts ORDER BY id DESC LIMIT 1 OFFSET ?)',
                   (MAX_ATTEMPTS,))


def recent(home, body):
    """Read one profile's latest rows; no inherited path or SQL from callers."""
    if not isinstance(body, dict) or set(body) - {'child_session_id', 'limit'}:
        raise ValueError('speed-evidence accepts only child_session_id and limit')
    limit = body.get('limit', 20)
    child = body.get('child_session_id')
    if type(limit) is not int or not 1 <= limit <= MAX_READ or ('child_session_id' in body and token(child) is None):
        raise ValueError('invalid speed evidence query')
    path = _path(home, write=False)
    rows = []
    if path is not None:
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=.05)) as db:
            db.execute('PRAGMA trusted_schema=OFF')
            db.row_factory = sqlite3.Row
            where = 'WHERE child_session_id=?' if child is not None else ''
            args = (child, limit) if child is not None else (limit,)
            for raw in db.execute(f"SELECT id, observed_at, {', '.join(_COLUMNS)} FROM attempts "
                                  f'{where} ORDER BY id DESC LIMIT ?', args):
                row = {key: token(raw[key]) for key in _COLUMNS}
                row['attempt_sequence'] = raw['id']
                row['observed_at'] = raw['observed_at'] if type(raw['observed_at']) in (float, int) else None
                row['fallback_activated'] = (bool(raw['fallback_activated'])
                                             if raw['fallback_activated'] in (0, 1) else None)
                served, requested = row['provider_served_tier'], row['requested_service_tier']
                row['served_tier_status'] = ('unavailable' if served is None else
                    'reported' if requested is None else 'matched' if served == requested else 'reported_different')
                rows.append(row)
    return {'schema': 1, 'request_observed_at': 'llm_execution', 'rows': rows}
