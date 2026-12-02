"""Demo entry: the ordinary workday plus the controlled retirement handling."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from retirement_lab import create_one_item, desks
from tests import test_workday


def print_step(label, status, value):
    print(f'{label}: {status} ' + json.dumps(value, ensure_ascii=False, sort_keys=True), flush=True)


def run_narrative():
    with desks() as (recording, signing):
        proof = create_one_item(recording)
        item, = proof['items']
        batch = 'B'
        print_step('controlled-batch', *recording.relay.request(
            'POST', '/controlled-batches', {'batch_id': batch, 'proof_id': proof['proof_id']}))
        status, a1 = recording.relay.request('POST', '/readings', {
            'batch_id': batch, 'proof_id': proof['proof_id'],
            'item_id': item['item_id'], 'text': item['text'],
        })
        print_step('reading-A1', status, a1)

        status, d1 = signing.relay.request('POST', '/controlled-handoffs', {'draft_id': 'D1', 'batch_id': batch})
        print_step('prepare-D1', status, d1)
        signing.relay.drop_next_reply('POST', '/controlled-handoffs')
        try:
            signing.relay.request('POST', '/controlled-handoffs', {'draft_id': 'D2', 'batch_id': batch})
        except Exception:
            pass
        status, d2 = signing.relay.dropped[-1][1][0], json.loads(signing.relay.dropped[-1][1][2])
        print_step('prepare-D2-dropped', status, d2)
        print_step('cancel-D1', *signing.relay.request(
            'POST', '/controlled-handoff-actions',
            {'request_id': 'R-cancel-D1', 'draft_id': 'D1', 'action': 'cancel'}))
        print_step('request-retirement', *recording.relay.request(
            'POST', '/take-retirements',
            {'request_id': 'R1', 'batch_id': batch, 'take_id': a1['take_id']}))

        recording.stop()
        print_step('issue-D2-recording-down', *signing.relay.request(
            'POST', '/controlled-handoff-actions',
            {'request_id': 'R-issue-D2', 'draft_id': 'D2', 'action': 'issue'}))
        recording.start()
        print_step('replay-prepare-D2', *signing.relay.replay_dropped())
        print_step('deliver-outcome', *recording.relay.request(
            'POST', '/draft-outcomes',
            {'request_id': 'R-issue-D2', 'draft_id': 'D2', 'batch_id': batch, 'outcome': 'issued'}))
        signing.stop()
        print_step('retirement-signing-down', *recording.relay.request(
            'POST', '/take-retirements',
            {'request_id': 'R1', 'batch_id': batch, 'take_id': a1['take_id']}))
        signing.start()
        print_step('progress', *recording.relay.request('GET', f'/progress?batch_id={batch}'))
        print_step('query-retirement', *recording.relay.request('GET', '/take-retirements?request_id=R1'))
        print_step('new-draft-after-retirement', *signing.relay.request(
            'POST', '/controlled-handoffs', {'draft_id': 'D3', 'batch_id': batch}))
        print_step('ordinary-handoff-on-controlled', *recording.relay.request(
            'POST', '/handoffs', {'batch_id': batch}))


def main():
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(test_workday.WorkdayTests)
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    if not result.wasSuccessful():
        return 1
    run_narrative()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
