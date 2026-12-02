from proof.history import read_proof
from recording.batches import read_batch
from recording.comparison import compare_takes
from recording.controlled import controlled_proof, read_controlled_batch
from recording.takes import read_batch_takes
from source.database import BusinessError


def get_progress(db, batch_id):
    batch = read_batch(db, batch_id)
    if batch is None:
        raise BusinessError(404, 'unknown_batch')
    proof = controlled_proof(db, batch_id) or read_proof(db, batch['proof_id'])
    takes = read_batch_takes(db, batch_id)
    comparisons = compare_takes(proof['items'], takes)
    result = dict(batch, items=proof['items'], **comparisons)
    if read_controlled_batch(db, batch_id):
        result['takes'] = _take_views(db, batch_id, takes)
    return result


def _take_views(db, batch_id, takes):
    statuses = _retirement_statuses(db, batch_id)
    return [dict(take, retirement_status=statuses.get(take['take_id'], 'active')) for take in takes]


def _retirement_statuses(db, batch_id):
    rows = db.execute('''
        SELECT take_id, status FROM take_retirements WHERE batch_id = ?
    ''', (batch_id,)).fetchall()
    return {row['take_id']: row['status'] for row in rows}
