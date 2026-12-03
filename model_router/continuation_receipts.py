"""Bounded, private runtime evidence. Receipts veto, never confer native ownership.

No lease expiry: death while claimed/running cannot refund a previous run.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import stat
from pathlib import Path
from uuid import uuid4

from .timeouts import _inspect_path, _unique_object

STORE_NAME = 'native-continuation-receipts.json'
MAX_RECEIPTS = 256
MAX_STORE_BYTES = 512 * 1024
ROUTED = ('model-router', 'model-router-profiles', 'model-router-auto')
FROZEN = {'backend', 'origin', 'execution', 'slot', 'selector', 'profile', 'budget', 'explicit', 'route', 'goal'}
FIELDS = FROZEN | {'sid', 'owner', 'session', 'consumed_ms', 'runs', 'state', 'nonce', 'native_run', 'native_route'}


class ReceiptError(ValueError):
    pass


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(',', ':'),
                                     allow_nan=False).encode('ascii')).hexdigest()


def ident(value):
    return isinstance(value, str) and 0 < len(value) <= 256 and value == value.strip() and value.isprintable()


def valid(row, sid):
    from .native_delegation import PURPOSE_SLOTS, is_custom_slot, _profile, _timeout
    if not isinstance(row, dict) or row.keys() != FIELDS or row['sid'] != sid:
        return False
    if not all(ident(row[k]) for k in ('sid', 'owner', 'session', 'backend', 'slot')):
        return False
    if not (_timeout(row['budget']) and math.isfinite(row['budget']) and type(row['explicit']) is bool
            and type(row['consumed_ms']) is int and 0 <= row['consumed_ms'] < 2**63
            and type(row['runs']) is int and 1 <= row['runs'] < 2**31
            and re.fullmatch('[0-9a-f]{32}', row['nonce']) and re.fullmatch('[0-9a-f]{64}', row['goal'])
            and row['state'] in ('running', 'claimed', 'closed', 'void')):
        return False
    if any(row[k] is not None and not re.fullmatch('[0-9a-f]{64}', row[k]) for k in ('native_run','native_route')):
        return False
    if row['state'] in ('claimed', 'closed') and not re.fullmatch('[0-9a-f]{64}', row['native_run'] or ''):
        return False
    if row['execution'] == 'ordinary':
        return row['backend'] == 'default' and row['route'] is None and row['slot'] == 'ordinary'
    if row['backend'] not in ROUTED or not re.fullmatch('[0-9a-f]{64}', row['route'] or ''):
        return False
    _profile(row['origin'])
    if row['execution'] == 'model':
        purpose = row['selector']
        return (row['backend'] != 'model-router-profiles' and row['profile'] is None and
                (PURPOSE_SLOTS.get(purpose) == row['slot'] or (is_custom_slot(purpose) and purpose == row['slot'])))
    return (row['execution'] == 'profile' and row['backend'] != 'model-router' and row['slot'] == 'profile'
            and _profile(row['profile']) == row['profile'] and row['selector'] in (None, row['profile']))


class ReceiptStore:
    def __init__(self, home: Path):
        self.path = home / 'plugin-data' / 'model-router' / STORE_NAME
        self.lock = self.path.with_suffix('.lock')

    def _check_paths(self):
        for path in (self.path, self.lock):
            info = _inspect_path(path)
            if info and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
                raise ReceiptError('unsafe path')

    def _read(self):
        self._check_paths()
        try:
            with self.path.open('rb') as stream:
                raw = stream.read(MAX_STORE_BYTES + 1)
        except FileNotFoundError:
            return {}
        if len(raw) > MAX_STORE_BYTES:
            raise ReceiptError('capacity')
        doc = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_object)
        if (not isinstance(doc, dict) or doc.keys() != {'schema', 'receipts', 'checksum'} or type(doc['schema']) is not int
                or doc['schema'] != 1 or not isinstance(doc['receipts'], dict) or len(doc['receipts']) > MAX_RECEIPTS
                or doc['checksum'] != digest(doc['receipts'])
                or not all(valid(row, sid) for sid, row in doc['receipts'].items())):
            raise ReceiptError('invalid receipt store')
        return doc['receipts']

    def lookup(self, sid):
        return self._read().get(sid)

    def _update(self, sid, change):
        from .service import _FileLock, _atomic_write
        self._check_paths()
        with _FileLock(self.lock, timeout=2):
            rows = self._read()
            row = change(rows.get(sid))
            if row is None:
                raise ReceiptError('receipt changed')
            if not valid(row, sid):
                raise ReceiptError('invalid receipt')
            rows[sid] = row
            if len(rows) > MAX_RECEIPTS:
                # An evicted child is never adopted. Do not displace live reservations.
                oldest = next((k for k,v in rows.items() if k != sid and v['state'] in ('closed', 'void')), None)
                if oldest is None:
                    raise ReceiptError('capacity')
                del rows[oldest]
            raw = json.dumps({'schema': 1, 'receipts': rows, 'checksum': digest(rows)}, separators=(',', ':'), allow_nan=False).encode()
            if len(raw) > MAX_STORE_BYTES:
                raise ReceiptError('capacity')
            _atomic_write(self.path, raw, self._check_paths)
            return row

    def spawn(self, sid, frozen, owner, session):
        def create(old):
            if old is not None:
                return {**old, 'state': 'void'}  # recycled ID is not a continuation
            return {**frozen, 'sid': sid, 'owner': owner, 'session': session, 'consumed_ms': 0, 'runs': 1,
                    'nonce': uuid4().hex, 'state': 'running', 'native_run': None, 'native_route': None}
        return self._update(sid, create)

    def claim(self, row):
        return self._update(row['sid'], lambda old: {**old, 'state': 'claimed', 'nonce': uuid4().hex}
                            if old == row and old['state'] == 'closed' else None)

    def move(self, row, source, target, **updates):
        return self._update(row['sid'], lambda old: {**old, **updates, 'state': target}
                            if old and old['nonce'] == row['nonce'] and old['state'] == source else None)

    def invalidate(self, sid):
        row = self.lookup(sid)
        if row and row['state'] != 'void':
            self._update(sid, lambda old: {**old, 'state': 'void'} if old else None)
