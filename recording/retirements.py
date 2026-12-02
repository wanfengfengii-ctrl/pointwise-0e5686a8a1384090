import json
from urllib.parse import quote

from recording.adoption import controlled_adoptions
from recording.controlled import read_controlled_batch
from recording.takes import read_batch_takes
from source.database import BusinessError, read_transaction, write_transaction
from source.peer import PeerUnavailable, request as peer_request


def initialize_controlled_recording(db):
    db.execute('''
        CREATE TABLE IF NOT EXISTS take_retirements (
            request_id TEXT PRIMARY KEY,
            batch_id TEXT NOT NULL,
            take_id INTEGER NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('pending', 'retired')),
            snapshot_json TEXT NOT NULL DEFAULT '{}'
        )
    ''')
    db.execute('''
        CREATE UNIQUE INDEX IF NOT EXISTS retired_take_once
        ON take_retirements (batch_id, take_id) WHERE status = 'retired'
    ''')
    db.execute('''
        CREATE TABLE IF NOT EXISTS draft_claims (
            draft_id TEXT NOT NULL,
            item_id TEXT NOT NULL,
            batch_id TEXT NOT NULL,
            take_id INTEGER NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('open', 'issued', 'cancelled', 'withdrawn')),
            request_id TEXT,
            PRIMARY KEY (draft_id, item_id)
        )
    ''')


def read_retirement_row(db, request_id):
    row = db.execute('''
        SELECT request_id, batch_id, take_id, status, snapshot_json
        FROM take_retirements WHERE request_id = ?
    ''', (request_id,)).fetchone()
    return dict(row) if row is not None else None


def _validate_controlled_batch(db, batch_id):
    if read_controlled_batch(db, batch_id) is None:
        if db.execute('SELECT 1 FROM recording_batches WHERE batch_id = ?', (batch_id,)).fetchone():
            raise BusinessError(409, 'not_a_controlled_batch')
        raise BusinessError(404, 'unknown_batch')


def _find_take(db, batch_id, take_id):
    return next((take for take in read_batch_takes(db, batch_id) if take['take_id'] == take_id), None)


def _validate_take(db, batch_id, take_id):
    _validate_controlled_batch(db, batch_id)
    take = _find_take(db, batch_id, take_id)
    if take is not None:
        return take
    if db.execute('SELECT 1 FROM takes WHERE take_id = ?', (take_id,)).fetchone():
        raise BusinessError(409, 'take_batch_mismatch')
    raise BusinessError(404, 'unknown_take')


def _open_claims(db, batch_id, take_id):
    return [dict(row) for row in db.execute('''
        SELECT draft_id, item_id, take_id, status FROM draft_claims
        WHERE batch_id = ? AND take_id = ? AND status = 'open'
        ORDER BY draft_id, item_id
    ''', (batch_id, take_id))]


def _conclude_claim(db, draft_id, item_id, outcome, request_id=None):
    if outcome not in ('issued', 'cancelled'):
        raise BusinessError(400, 'invalid_outcome')
    row = db.execute('''
        SELECT status FROM draft_claims WHERE draft_id = ? AND item_id = ?
    ''', (draft_id, item_id)).fetchone()
    if row is None:
        raise BusinessError(404, 'unknown_draft_claim')
    if row['status'] != 'open':
        if row['status'] != outcome:
            raise BusinessError(409, 'draft_claim_conflict')
        return {'draft_id': draft_id, 'item_id': item_id, 'status': outcome}
    db.execute('''
        UPDATE draft_claims SET status = ?, request_id = ?
        WHERE draft_id = ? AND item_id = ?
    ''', (outcome, request_id, draft_id, item_id))
    return {'draft_id': draft_id, 'item_id': item_id, 'status': outcome}


def register_draft_claims(db, draft_id, batch_id):
    if not isinstance(draft_id, str) or not draft_id:
        raise BusinessError(400, 'invalid_draft_id')
    _validate_controlled_batch(db, batch_id)
    adoption = controlled_adoptions(db, batch_id)

    if adoption['pending_item_ids']:
        return 409, {
            'status': 'pending',
            'batch_id': batch_id,
            'proof_id': adoption['proof_id'],
            'pending_item_ids': adoption['pending_item_ids'],
        }
    if adoption['retired_items']:
        raise BusinessError(409, 'take_retired')
    if adoption['pending_retirement_items']:
        return 202, {
            'status': 'pending',
            'draft_id': draft_id,
            'batch_id': batch_id,
            'proof_id': adoption['proof_id'],
            'pending_retirement_items': adoption['pending_retirement_items'],
        }

    wanted = [(entry['item_id'], entry['adopted_from']['take_id']) for entry in adoption['items']]
    existing = db.execute('''
        SELECT item_id, take_id, status FROM draft_claims WHERE draft_id = ?
    ''', (draft_id,)).fetchall()
    existing_by_item = {row['item_id']: row for row in existing}
    for item_id, take_id in wanted:
        row = existing_by_item.get(item_id)
        if row is not None and row['take_id'] != take_id:
            raise BusinessError(409, 'draft_claim_conflict')
    for item_id, take_id in wanted:
        if item_id in existing_by_item:
            continue
        db.execute('''
            INSERT INTO draft_claims (draft_id, item_id, batch_id, take_id, status)
            VALUES (?, ?, ?, ?, 'open')
        ''', (draft_id, item_id, batch_id, take_id))
    return 201, {
        'status': 'prepared',
        'draft_id': draft_id,
        'batch_id': batch_id,
        'proof_id': adoption['proof_id'],
        'items': adoption['items'],
    }


def record_draft_outcome(db, draft_id, batch_id, request_id, outcome):
    """Late delivery of an outcome already decided on the signing desk."""
    if not isinstance(request_id, str) or not request_id:
        raise BusinessError(400, 'invalid_request_id')
    if outcome not in ('issued', 'cancelled'):
        raise BusinessError(400, 'invalid_outcome')
    rows = db.execute('''
        SELECT item_id, status FROM draft_claims WHERE draft_id = ? AND batch_id = ?
    ''', (draft_id, batch_id)).fetchall()
    if not rows:
        raise BusinessError(404, 'unknown_draft_claim')
    for row in rows:
        if row['status'] == 'open':
            _conclude_claim(db, draft_id, row['item_id'], outcome, request_id)
    return 201, {
        'status': outcome,
        'draft_id': draft_id,
        'batch_id': batch_id,
        'request_id': request_id,
    }


def _pending_snapshot(request_id, batch_id, take_id, claims):
    return {
        'status': 'pending',
        'request_id': request_id,
        'batch_id': batch_id,
        'take_id': take_id,
        'pending_draft_ids': sorted({claim['draft_id'] for claim in claims}),
        'pending_claims': [
            {'draft_id': claim['draft_id'], 'item_id': claim['item_id'], 'take_id': claim['take_id']}
            for claim in claims
        ],
    }


def retire_take(database_path, peer_url, request_id, batch_id, take_id):
    with write_transaction(database_path) as db:
        response = _begin_retirement(db, request_id, batch_id, take_id)
    if response is not None:
        return response
    with read_transaction(database_path) as db:
        claims = _open_claims(db, batch_id, take_id)
    outcomes = _query_peer_status(peer_url, claims)
    with write_transaction(database_path) as db:
        _apply_peer_statuses(db, batch_id, take_id, outcomes)
    with write_transaction(database_path) as db:
        return _finish_retirement(db, request_id, batch_id, take_id)


def _begin_retirement(db, request_id, batch_id, take_id):
    """Record the pending application, returning a final reply when already settled."""
    existing = read_retirement_row(db, request_id)
    if existing is not None:
        if existing['batch_id'] != batch_id or existing['take_id'] != take_id:
            raise BusinessError(409, 'retirement_request_conflict')
        if existing['status'] == 'retired':
            return 201, json.loads(existing['snapshot_json'])
        return None
    _validate_take(db, batch_id, take_id)
    rows = db.execute('''
        SELECT request_id, status FROM take_retirements
        WHERE batch_id = ? AND take_id = ? AND request_id <> ?
    ''', (batch_id, take_id, request_id)).fetchall()
    if any(row['status'] == 'retired' for row in rows):
        raise BusinessError(409, 'take_already_retired')
    if rows:
        raise BusinessError(409, 'retirement_already_requested')
    if _open_claims(db, batch_id, take_id):
        db.execute('''
            INSERT INTO take_retirements (request_id, batch_id, take_id, status, snapshot_json)
            VALUES (?, ?, ?, 'pending', '{}')
        ''', (request_id, batch_id, take_id))
    return None


def _finish_retirement(db, request_id, batch_id, take_id):
    claims = _open_claims(db, batch_id, take_id)
    if claims:
        return 202, _pending_snapshot(request_id, batch_id, take_id, claims)
    return _retire(db, request_id, batch_id, take_id)


def _query_peer_status(peer_url, claims):
    """Ask the signing desk which of our claims it already settled."""
    outcomes = {}
    if peer_url is None:
        return outcomes
    for claim in claims:
        try:
            status, reply = peer_request(
                peer_url, 'GET',
                '/controlled-handoffs?draft_id=' + quote(claim['draft_id'], safe=''),
            )
        except PeerUnavailable:
            return outcomes
        if status == 404:
            outcomes[claim['draft_id']] = 'withdrawn'
        elif status == 200 and isinstance(reply, dict):
            outcome = reply.get('status')
            if outcome in ('issued', 'cancelled'):
                outcomes[claim['draft_id']] = outcome
    return outcomes


def _apply_peer_statuses(db, batch_id, take_id, outcomes):
    for claim in _open_claims(db, batch_id, take_id):
        outcome = outcomes.get(claim['draft_id'])
        if outcome == 'withdrawn':
            db.execute('''
                UPDATE draft_claims SET status = 'withdrawn'
                WHERE draft_id = ? AND item_id = ?
            ''', (claim['draft_id'], claim['item_id']))
        elif outcome in ('issued', 'cancelled'):
            _conclude_claim(db, claim['draft_id'], claim['item_id'], outcome, None)


def request_retirement(db, request_id, batch_id, take_id):
    """Synchronous (lock-holding) variant used by the single-process service."""
    if not isinstance(request_id, str) or not request_id:
        raise BusinessError(400, 'invalid_request_id')
    response = _begin_retirement(db, request_id, batch_id, take_id)
    if response is not None:
        return response
    return _finish_retirement(db, request_id, batch_id, take_id)


def _retire(db, request_id, batch_id, take_id):
    snapshot = {
        'status': 'retired',
        'request_id': request_id,
        'batch_id': batch_id,
        'take_id': take_id,
        'receipt': f'retirement:{request_id}',
    }
    encoded = json.dumps(snapshot, ensure_ascii=False)
    if read_retirement_row(db, request_id) is None:
        db.execute('''
            INSERT INTO take_retirements (request_id, batch_id, take_id, status, snapshot_json)
            VALUES (?, ?, ?, 'retired', ?)
        ''', (request_id, batch_id, take_id, encoded))
    else:
        db.execute('''
            UPDATE take_retirements SET status = 'retired', snapshot_json = ?
            WHERE request_id = ?
        ''', (encoded, request_id))
    return 201, snapshot


def read_retirement(db, request_id):
    row = read_retirement_row(db, request_id)
    if row is None:
        raise BusinessError(404, 'unknown_retirement')
    if row['status'] == 'retired':
        return json.loads(row['snapshot_json'])
    return _pending_snapshot(row['request_id'], row['batch_id'], row['take_id'],
                             _open_claims(db, row['batch_id'], row['take_id']))
