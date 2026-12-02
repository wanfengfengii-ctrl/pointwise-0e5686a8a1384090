import json

from proof.history import read_proof
from recording.batches import read_batch
from source.database import BusinessError


def initialize_controlled_batches(db):
    db.execute('''
        CREATE TABLE IF NOT EXISTS controlled_batches (
            batch_id TEXT PRIMARY KEY,
            proof_id INTEGER NOT NULL REFERENCES proofs(proof_id),
            proof_json TEXT NOT NULL
        )
    ''')


def open_controlled_batch(db, batch_id, proof_id):
    existing = read_controlled_batch(db, batch_id)
    if existing:
        if existing['proof_id'] != proof_id:
            raise BusinessError(409, 'controlled_batch_conflict')
        return controlled_batch_result(existing)
    if read_batch(db, batch_id) is not None:
        raise BusinessError(409, 'batch_already_started')
    proof = read_proof(db, proof_id)
    db.execute('''
        INSERT INTO recording_batches (batch_id, proof_id) VALUES (?, ?)
    ''', (batch_id, proof_id))
    db.execute('''
        INSERT INTO controlled_batches (batch_id, proof_id, proof_json) VALUES (?, ?, ?)
    ''', (batch_id, proof_id, json.dumps(proof, ensure_ascii=False)))
    return controlled_batch_result({'batch_id': batch_id, 'proof_id': proof_id})


def read_controlled_batch(db, batch_id):
    row = db.execute('''
        SELECT batch_id, proof_id, proof_json FROM controlled_batches WHERE batch_id = ?
    ''', (batch_id,)).fetchone()
    return dict(row) if row is not None else {}


def read_controlled_batch_result(db, batch_id):
    row = read_controlled_batch(db, batch_id)
    if not row:
        raise BusinessError(404, 'unknown_controlled_batch')
    return controlled_batch_result(row)


def controlled_batch_result(row):
    batch_id = row['batch_id']
    return {
        'status': 'controlled',
        'batch_id': batch_id,
        'proof_id': row['proof_id'],
        'receipt': f'controlled-batch:{batch_id}',
    }


def controlled_proof(db, batch_id):
    row = read_controlled_batch(db, batch_id)
    return json.loads(row['proof_json']) if row else None
