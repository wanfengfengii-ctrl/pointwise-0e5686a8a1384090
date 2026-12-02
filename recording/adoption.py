from handoff.retake_review import read_confirmed_retakes
from recording.progress import get_progress
from recording.status import retirement_status


def controlled_adoptions(db, batch_id):
    progress = get_progress(db, batch_id)
    retakes = read_confirmed_retakes(db, batch_id)
    adopted = []
    pending_items = []
    retired_items = []
    pending_retirement_items = []
    for item in progress['items']:
        item_id = item['item_id']
        if item_id in retakes:
            source = retakes[item_id]
            kind = 'retake'
        elif item_id in progress['eligible_originals']:
            source = progress['eligible_originals'][item_id]
            kind = 'original'
        else:
            pending_items.append(item_id)
            continue
        status = retirement_status(db, batch_id, source['take_id'])
        if status == 'retired':
            retired_items.append({'item_id': item_id, 'take_id': source['take_id']})
            continue
        if status == 'pending':
            pending_retirement_items.append({'item_id': item_id, 'take_id': source['take_id']})
            continue
        adopted.append({
            'item_id': item_id,
            'sequence': item['sequence'],
            'text': source['text'],
            'proof_origin': item['origin'],
            'adopted_from': {
                'kind': kind,
                'batch_id': source['batch_id'],
                'item_id': source['item_id'],
                'take_id': source['take_id'],
                'take_no': source['take_no'],
            },
        })
    return {
        'batch_id': batch_id,
        'proof_id': progress['proof_id'],
        'items': adopted,
        'pending_item_ids': pending_items,
        'retired_items': retired_items,
        'pending_retirement_items': pending_retirement_items,
    }
