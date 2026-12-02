import argparse
import os
from http.server import ThreadingHTTPServer

from handoff.drafts import initialize_controlled_drafts
from handoff.history import initialize_handoffs
from handoff.retake_review import initialize_retake_reviews
from proof.cues import initialize_cues
from proof.history import initialize_proofs
from recording.batches import initialize_batches
from recording.controlled import initialize_controlled_batches
from recording.retirements import initialize_controlled_recording
from recording.takes import initialize_takes
from revision.breakpoint_lookup import initialize_breakpoint_relations
from revision.versions import initialize_versions
from source.breakpoints import initialize_original_breakpoints
from source.database import write_transaction
from source.http_api import make_request_handler
from source.intake import initialize_manuscripts
from source.segments import initialize_segments


ROLES = {'recording', 'signing'}


def initialize_database(database_path, role=None):
    initializers = [
        initialize_manuscripts,
        initialize_segments,
        initialize_original_breakpoints,
        initialize_versions,
        initialize_breakpoint_relations,
        initialize_cues,
        initialize_proofs,
        initialize_batches,
        initialize_takes,
        initialize_retake_reviews,
        initialize_handoffs,
        initialize_controlled_batches,
        initialize_controlled_recording,
        initialize_controlled_drafts,
    ]
    with write_transaction(database_path) as db:
        for initialize in initializers:
            initialize(db)


def create_server(database_path, port, host='127.0.0.1', role=None, peer_url=None):
    if host != '127.0.0.1':
        raise ValueError('service host must be 127.0.0.1')
    if role not in ROLES and role is not None:
        raise ValueError('unknown desk role')
    initialize_database(database_path, role)
    handler = make_request_handler(database_path, role=role, peer_url=peer_url)

    class ReadyHandler(handler):
        def do_GET(self):
            if self.path == '/health':
                self._send_json(200, {'status': 'ready'})
            else:
                super().do_GET()

    return ThreadingHTTPServer((host, port), ReadyHandler)


def main(argv=None):
    parser = argparse.ArgumentParser(description='Local audio lesson proof and recording service')
    parser.add_argument('--db', required=True, help='SQLite database path')
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--host', choices=('127.0.0.1',), default='127.0.0.1')
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        parser.error('--port must be between 0 and 65535')
    role = os.environ.get('STUDIO_ROLE')
    if role not in ROLES:
        role = None
    peer_url = os.environ.get('STUDIO_PEER_URL')
    with create_server(args.db, args.port, args.host, role=role, peer_url=peer_url) as server:
        host, port = server.server_address
        print(f'Listening on http://{host}:{port}', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
