import json

from handoff.history import store_handoff
from source.database import BusinessError, read_transaction, write_transaction
from source.peer import PeerUnavailable, request as peer_request


def initialize_controlled_drafts(db):
    db.execute('''
        CREATE TABLE IF NOT EXISTS controlled_drafts (
            draft_id TEXT PRIMARY KEY,
            batch_id TEXT NOT NULL,
            proof_id INTEGER NOT NULL,
            items_json TEXT NOT NULL,
            prepare_json TEXT NOT NULL DEFAULT '{}',
            outcome TEXT NOT NULL DEFAULT 'prepared'
                CHECK (outcome IN ('prepared', 'issued', 'cancelled')),
            action_request_id TEXT,
            handoff_id INTEGER
        )
    ''')
    db.execute('''
        CREATE TABLE IF NOT EXISTS controlled_actions (
            request_id TEXT PRIMARY KEY,
            draft_id TEXT NOT NULL,
            batch_id TEXT NOT NULL,
            action TEXT NOT NULL CHECK (action IN ('issue', 'cancel')),
            response_json TEXT NOT NULL
        )
    ''')


def _select_draft(db, draft_id):
    return db.execute('''
        SELECT draft_id, batch_id, proof_id, items_json, prepare_json, outcome, handoff_id
        FROM controlled_drafts WHERE draft_id = ?
    ''', (draft_id,)).fetchone()


def _row_view(row):
    view = {
        'status': row['outcome'],
        'draft_id': row['draft_id'],
        'batch_id': row['batch_id'],
        'proof_id': row['proof_id'],
        'items': json.loads(row['items_json']),
        'receipt': f'draft:{row["draft_id"]}',
    }
    if row['handoff_id'] is not None:
        view['handoff_id'] = row['handoff_id']
    return view


def _prepare_view(row):
    if row['prepare_json'] and row['prepare_json'] != '{}':
        return json.loads(row['prepare_json'])
    return _row_view(row)


def prepare_draft(db, draft_id, batch_id, proof_id, items):
    if not isinstance(draft_id, str) or not draft_id:
        raise BusinessError(400, 'invalid_draft_id')
    row = _select_draft(db, draft_id)
    if row is not None:
        if row['batch_id'] != batch_id:
            raise BusinessError(409, 'draft_batch_conflict')
        return 201, _prepare_view(row)
    prepared = {
        'status': 'prepared',
        'draft_id': draft_id,
        'batch_id': batch_id,
        'proof_id': proof_id,
        'items': items,
        'receipt': f'draft:{draft_id}',
    }
    try:
        db.execute('''
            INSERT INTO controlled_drafts (draft_id, batch_id, proof_id, items_json, prepare_json)
            VALUES (?, ?, ?, ?, ?)
        ''', (draft_id, batch_id, proof_id, json.dumps(items, ensure_ascii=False),
              json.dumps(prepared, ensure_ascii=False)))
    except Exception:
        row = _select_draft(db, draft_id)
        if row is None:
            raise
        if row['batch_id'] != batch_id:
            raise BusinessError(409, 'draft_batch_conflict')
        return 201, _prepare_view(row)
    return 201, prepared


def read_draft(db, draft_id):
    row = _select_draft(db, draft_id)
    if row is None:
        raise BusinessError(404, 'unknown_draft')
    return _row_view(row)


def read_action(db, request_id):
    row = db.execute('''
        SELECT response_json FROM controlled_actions WHERE request_id = ?
    ''', (request_id,)).fetchone()
    if row is None:
        raise BusinessError(404, 'unknown_action')
    return json.loads(row['response_json'])


OUTCOMES = {'issue': 'issued', 'cancel': 'cancelled'}


def _deliver(peer_url, request_id, draft_id, batch_id, action):
    if peer_url is None:
        return
    try:
        peer_request(peer_url, 'POST', '/draft-outcomes', {
            'request_id': request_id,
            'draft_id': draft_id,
            'batch_id': batch_id,
            'outcome': OUTCOMES[action],
        })
    except PeerUnavailable:
        return


def act_on_draft(db, request_id, draft_id, action):
    if not isinstance(request_id, str) or not request_id:
        raise BusinessError(400, 'invalid_request_id')
    if not isinstance(draft_id, str) or not draft_id:
        raise BusinessError(400, 'invalid_draft_id')
    if action not in ('issue', 'cancel'):
        raise BusinessError(400, 'invalid_action')

    existing = db.execute('''
        SELECT draft_id, action, response_json FROM controlled_actions WHERE request_id = ?
    ''', (request_id,)).fetchone()
    if existing is not None:
        if existing['draft_id'] != draft_id or existing['action'] != action:
            raise BusinessError(409, 'action_request_conflict')
        return 201, json.loads(existing['response_json'])

    draft = _select_draft(db, draft_id)
    if draft is None:
        raise BusinessError(404, 'unknown_draft')
    if draft['outcome'] != 'prepared':
        raise BusinessError(409, 'draft_already_settled')

    items = json.loads(draft['items_json'])
    if action == 'issue':
        snapshot = store_handoff(db, draft['batch_id'], draft['proof_id'], items)
        response = dict(snapshot, draft_id=draft_id, request_id=request_id)
        db.execute('''
            UPDATE controlled_drafts SET outcome = 'issued', action_request_id = ?, handoff_id = ?
            WHERE draft_id = ?
        ''', (request_id, snapshot['handoff_id'], draft_id))
    else:
        response = {
            'status': 'cancelled',
            'draft_id': draft_id,
            'batch_id': draft['batch_id'],
            'request_id': request_id,
            'receipt': f'cancel:{request_id}',
        }
        db.execute('''
            UPDATE controlled_drafts SET outcome = 'cancelled', action_request_id = ?
            WHERE draft_id = ?
        ''', (request_id, draft_id))
    db.execute('''
        INSERT INTO controlled_actions (request_id, draft_id, batch_id, action, response_json)
        VALUES (?, ?, ?, ?, ?)
    ''', (request_id, draft_id, draft['batch_id'], action, json.dumps(response, ensure_ascii=False)))
    return 201, response


def prepare_on_signing(database_path, peer_url, draft_id, batch_id):
    with read_transaction(database_path) as db:
        row = _select_draft(db, draft_id)
        if row is not None:
            if row['batch_id'] != batch_id:
                raise BusinessError(409, 'draft_batch_conflict')
            return 201, _prepare_view(row)
    if peer_url is None:
        raise BusinessError(503, 'desk_unreachable')
    try:
        status, reply = peer_request(
            peer_url, 'POST', '/retirement-claims',
            {'draft_id': draft_id, 'batch_id': batch_id},
        )
    except PeerUnavailable as exc:
        raise BusinessError(503, 'desk_unreachable') from exc
    if status == 202:
        return 202, reply
    if status in (400, 404, 409, 422):
        return status, reply
    if status != 201 or not isinstance(reply, dict) or 'items' not in reply:
        raise BusinessError(503, 'desk_unreachable')
    with write_transaction(database_path) as db:
        return prepare_draft(db, draft_id, batch_id, reply['proof_id'], reply['items'])


def perform_action(database_path, peer_url, request_id, draft_id, action):
    with write_transaction(database_path) as db:
        status, response = act_on_draft(db, request_id, draft_id, action)
    # Deliver after the local transaction commits, so replaying a request that
    # already settled still reports its outcome to the recording desk.
    _deliver(peer_url, request_id, draft_id, response['batch_id'], action)
    return status, response
