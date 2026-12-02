from http.server import BaseHTTPRequestHandler
import json
import re
from urllib.parse import parse_qs, urlsplit

from handoff.drafts import perform_action, prepare_on_signing, read_action, read_draft
from handoff.history import read_handoff
from handoff.issue import issue_handoff
from handoff.retake_review import confirm_retake
from proof.cues import register_cue
from proof.history import read_proof
from proof.issue import issue_proof
from recording.checkin import register_reading
from recording.controlled import open_controlled_batch, read_controlled_batch, read_controlled_batch_result
from recording.progress import get_progress
from recording.retirements import (
    read_retirement, record_draft_outcome, register_draft_claims, retire_take,
)
from revision.edits import apply_edit
from revision.version_reads import read_version
from source.database import BusinessError, read_transaction, write_transaction
from source.intake import import_manuscript, read_manuscript
from source.segments import validate_text


MAX_BODY_BYTES = 1024 * 1024
SQLITE_INT_MAX = 2**63 - 1


def _identifier(value, field):
    value = validate_text(value, field)
    if not value:
        raise BusinessError(400, f'invalid_{field}')
    return value


def _integer(value, field, minimum=1):
    if type(value) is not int or not minimum <= value <= SQLITE_INT_MAX:
        raise BusinessError(400, f'invalid_{field}')
    return value


def _segment_ids(values):
    if not isinstance(values, list) or not values:
        raise BusinessError(400, 'invalid_segment_ids')
    ids = [_identifier(value, 'segment_id') for value in values]
    if len(ids) != len(set(ids)):
        raise BusinessError(400, 'duplicate_segment_ids')
    return ids


def _edit_body(body):
    op = body.get('op')
    if op == 'delete':
        return {'op': 'delete', 'segment_ids': _segment_ids(body.get('segment_ids'))}
    if op == 'insert':
        return {
            'op': 'insert',
            'breakpoint_id': _integer(body.get('breakpoint_id'), 'breakpoint_id'),
            'text': validate_text(body.get('text'), 'text'),
        }
    raise BusinessError(400, 'invalid_op')


READ_ROUTES = {
    '/manuscripts': ('manuscript_id', _identifier, read_manuscript),
    '/versions': ('version_id', _integer, read_version),
    '/proofs': ('proof_id', _integer, read_proof),
    '/progress': ('batch_id', _identifier, get_progress),
    '/handoffs': ('handoff_id', _integer, read_handoff),
    '/controlled-batches': ('batch_id', _identifier, read_controlled_batch_result),
    '/take-retirements': ('request_id', _identifier, read_retirement),
    '/controlled-handoffs': ('draft_id', _identifier, read_draft),
    '/controlled-handoff-actions': ('request_id', _identifier, read_action),
}

ROLE_ROUTES = {
    'recording': {
        'GET': {'/manuscripts', '/versions', '/proofs', '/progress', '/handoffs',
                '/controlled-batches', '/take-retirements'},
        'POST': {'/manuscripts', '/edits', '/cues', '/proofs', '/readings', '/retakes',
                 '/handoffs', '/controlled-batches', '/retirement-claims', '/draft-outcomes',
                 '/take-retirements'},
    },
    'signing': {
        'GET': {'/handoffs', '/controlled-handoffs', '/controlled-handoff-actions'},
        'POST': {'/controlled-handoffs', '/controlled-handoff-actions'},
    },
}

PEER_WRITE_ROUTES = {'/take-retirements', '/controlled-handoffs', '/controlled-handoff-actions'}


def _check_role(role, method, path):
    if role is None:
        return
    allowed = ROLE_ROUTES.get(role)
    if allowed is None:
        raise BusinessError(400, 'invalid_role')
    if path not in allowed.get(method, set()):
        raise BusinessError(404, 'unknown_route')


def _dispatch_read(db, target, role=None, peer_url=None):
    _check_role(role, 'GET', target.path)
    route = READ_ROUTES.get(target.path)
    if route is None:
        raise BusinessError(404, 'unknown_route')
    field, validate, read = route
    try:
        query = parse_qs(
            target.query, keep_blank_values=True, strict_parsing=True,
            encoding='utf-8', errors='strict', max_num_fields=1,
        )
    except ValueError as exc:
        raise BusinessError(400, 'invalid_query') from exc
    if set(query) != {field} or len(query[field]) != 1:
        raise BusinessError(400, 'invalid_query')
    value = query[field][0]
    if validate is _integer:
        if re.fullmatch(r'[1-9][0-9]{0,18}', value) is None:
            raise BusinessError(400, f'invalid_{field}')
        value = int(value)
    return 200, read(db, validate(value, field))


def _dispatch_write(db, path, body, role=None, database_path=None):
    _check_role(role, 'POST', path)
    if path == '/manuscripts':
        return 201, import_manuscript(
            db, _identifier(body.get('manuscript_id'), 'manuscript_id'),
            body.get('segments'), body.get('breakpoint_positions'),
        )
    if path == '/edits':
        return 201, apply_edit(
            db, _identifier(body.get('manuscript_id'), 'manuscript_id'),
            _integer(body.get('parent_version_id'), 'parent_version_id'), _edit_body(body),
        )
    if path == '/cues':
        return 201, register_cue(
            db, _identifier(body.get('manuscript_id'), 'manuscript_id'),
            _integer(body.get('breakpoint_id'), 'breakpoint_id'),
            _integer(body.get('occurrence'), 'occurrence', minimum=-(2**63)),
            validate_text(body.get('text'), 'text'),
        )
    if path == '/proofs':
        return 201, issue_proof(db, _integer(body.get('version_id'), 'version_id'))
    if path == '/readings':
        return 201, register_reading(
            db, _identifier(body.get('batch_id'), 'batch_id'), _integer(body.get('proof_id'), 'proof_id'),
            _identifier(body.get('item_id'), 'item_id'), validate_text(body.get('text'), 'text'),
        )
    if path == '/retakes':
        return 201, confirm_retake(
            db, _identifier(body.get('batch_id'), 'batch_id'), _identifier(body.get('item_id'), 'item_id'),
            _integer(body.get('take_id'), 'take_id'),
        )
    if path == '/handoffs':
        batch_id = _identifier(body.get('batch_id'), 'batch_id')
        if read_controlled_batch(db, batch_id):
            raise BusinessError(409, 'controlled_batch_requires_draft')
        result = issue_handoff(db, batch_id)
        return (409 if result['status'] == 'pending' else 201), result
    if path == '/controlled-batches':
        return 201, open_controlled_batch(
            db, _identifier(body.get('batch_id'), 'batch_id'),
            _integer(body.get('proof_id'), 'proof_id'),
        )
    if path == '/retirement-claims':
        return register_draft_claims(
            db, _identifier(body.get('draft_id'), 'draft_id'),
            _identifier(body.get('batch_id'), 'batch_id'),
        )
    if path == '/draft-outcomes':
        outcome = body.get('outcome')
        if outcome not in ('issued', 'cancelled'):
            raise BusinessError(400, 'invalid_outcome')
        return record_draft_outcome(
            db, _identifier(body.get('draft_id'), 'draft_id'),
            _identifier(body.get('batch_id'), 'batch_id'),
            _identifier(body.get('request_id'), 'request_id'), outcome,
        )
    raise BusinessError(404, 'unknown_route')


def _dispatch_peer_write(database_path, peer_url, path, body, role=None):
    _check_role(role, 'POST', path)
    if path == '/take-retirements':
        return retire_take(
            database_path, peer_url,
            _identifier(body.get('request_id'), 'request_id'),
            _identifier(body.get('batch_id'), 'batch_id'),
            _integer(body.get('take_id'), 'take_id'),
        )
    if path == '/controlled-handoffs':
        return prepare_on_signing(
            database_path, peer_url,
            _identifier(body.get('draft_id'), 'draft_id'),
            _identifier(body.get('batch_id'), 'batch_id'),
        )
    if path == '/controlled-handoff-actions':
        request_id = _identifier(body.get('request_id'), 'request_id')
        draft_id = _identifier(body.get('draft_id'), 'draft_id')
        action = body.get('action')
        if action not in ('issue', 'cancel'):
            raise BusinessError(400, 'invalid_action')
        return perform_action(database_path, peer_url, request_id, draft_id, action)
    raise BusinessError(404, 'unknown_route')


def dispatch_request(db, method, path, body=None, role=None, peer_url=None, database_path=None):
    try:
        target = urlsplit(path)
    except ValueError as exc:
        raise BusinessError(400, 'invalid_target') from exc
    if target.scheme or target.netloc or target.fragment:
        raise BusinessError(400, 'invalid_target')
    if method == 'GET':
        return _dispatch_read(db, target, role, peer_url)
    if method == 'POST':
        if target.query or not isinstance(body, dict):
            raise BusinessError(400, 'invalid_request')
        return _dispatch_write(db, target.path, body, role, database_path)
    raise BusinessError(405, 'method_not_allowed')


def _reject_constant(value):
    raise ValueError(value)


def make_request_handler(database_path, role=None, peer_url=None):
    class RequestHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            self._handle('GET')

        def do_POST(self):
            self._handle('POST')

        def log_message(self, format, *args):
            pass

        def _read_json(self):
            length_header = self.headers.get('Content-Length', '')
            if self.headers.get_content_type() != 'application/json':
                raise BusinessError(400, 'expected_json_content_type')
            if re.fullmatch(r'[0-9]{1,10}', length_header) is None:
                raise BusinessError(400, 'invalid_content_length')
            length = int(length_header)
            if not 0 < length <= MAX_BODY_BYTES:
                raise BusinessError(400, 'invalid_content_length')
            raw = self.rfile.read(length)
            if len(raw) != length:
                raise BusinessError(400, 'incomplete_request_body')
            try:
                return json.loads(raw.decode('utf-8'), parse_constant=_reject_constant)
            except (ValueError, RecursionError) as exc:
                raise BusinessError(400, 'invalid_json') from exc

        def _handle(self, method):
            try:
                body = self._read_json() if method == 'POST' else None
                target = urlsplit(self.path)
                if method == 'POST' and not target.query and target.path in PEER_WRITE_ROUTES:
                    status, value = _dispatch_peer_write(database_path, peer_url, target.path, body, role)
                else:
                    transaction = write_transaction if method == 'POST' else read_transaction
                    with transaction(database_path) as db:
                        status, value = dispatch_request(
                            db, method, self.path, body, role=role, peer_url=peer_url,
                            database_path=database_path,
                        )
            except BusinessError as exc:
                status, value = exc.status, {'error': exc.code}
            self._send_json(status, value)

        def _send_json(self, status, value):
            data = json.dumps(value, ensure_ascii=False).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return RequestHandler
