import http.client
import json
import unittest

from retirement_lab import create_one_item, desks


class ControlledDeskCase(unittest.TestCase):
    def setUp(self):
        self.context = desks()
        self.recording, self.signing = self.context.__enter__()

    def tearDown(self):
        self.context.__exit__(None, None, None)

    def post(self, desk, path, body, status):
        actual, reply = desk.relay.request('POST', path, body)
        self.assertEqual(actual, status, reply)
        return reply

    def get(self, desk, path, status=200):
        actual, reply = desk.relay.request('GET', path)
        self.assertEqual(actual, status, reply)
        return reply

    def start_batch(self, batch_id='B'):
        proof = create_one_item(self.recording)
        item, = proof['items']
        self.post(self.recording, '/controlled-batches',
                  {'batch_id': batch_id, 'proof_id': proof['proof_id']}, 201)
        self.post(self.recording, '/readings', {
            'batch_id': batch_id, 'proof_id': proof['proof_id'],
            'item_id': item['item_id'], 'text': item['text'],
        }, 201)
        take = self.get(self.recording, f'/progress?batch_id={batch_id}')['takes'][0]
        return proof, take


class ControlledBatchTests(ControlledDeskCase):
    def test_controlled_batch_is_fixed_before_first_read(self):
        proof, _ = self.start_batch()
        self.assertEqual(self.get(self.recording, '/controlled-batches?batch_id=B'), {
            'status': 'controlled', 'batch_id': 'B', 'proof_id': proof['proof_id'],
            'receipt': 'controlled-batch:B',
        })
        self.post(self.recording, '/controlled-batches',
                  {'batch_id': 'B', 'proof_id': proof['proof_id']}, 201)
        self.post(self.recording, '/controlled-batches',
                  {'batch_id': 'B', 'proof_id': 999}, 409)
        # A proof that does not exist is unknown; a controlled batch already opened
        # as ordinary is covered by test_controlled_batch_cannot_be_ordinary.
        self.post(self.recording, '/controlled-batches',
                  {'batch_id': 'ordinary', 'proof_id': 999}, 404)

    def test_empty_batch_prepare_is_pending_before_first_read(self):
        proof = create_one_item(self.recording)
        self.post(self.recording, '/controlled-batches',
                  {'batch_id': 'B', 'proof_id': proof['proof_id']}, 201)
        blocked = self.post(self.signing, '/controlled-handoffs', {'draft_id': 'D1', 'batch_id': 'B'}, 409)
        self.assertEqual(blocked['status'], 'pending')
        self.assertEqual(blocked['pending_item_ids'], [proof['items'][0]['item_id']])

    def test_controlled_batch_cannot_be_ordinary(self):
        proof, _ = self.start_batch()
        self.post(self.recording, '/controlled-batches',
                  {'batch_id': 'B', 'proof_id': proof['proof_id']}, 201)
        self.post(self.recording, '/handoffs', {'batch_id': 'B'}, 409)

    def test_progress_lists_take_status(self):
        _, take = self.start_batch()
        progress = self.get(self.recording, '/progress?batch_id=B')
        self.assertEqual([t['take_id'] for t in progress['takes']], [take['take_id']])
        self.assertEqual(progress['takes'][0]['retirement_status'], 'active')

    def test_ordinary_batch_unaffected(self):
        proof = create_one_item(self.recording)
        item, = proof['items']
        self.post(self.recording, '/readings', {
            'batch_id': 'plain', 'proof_id': proof['proof_id'],
            'item_id': item['item_id'], 'text': item['text'],
        }, 201)
        handoff = self.post(self.recording, '/handoffs', {'batch_id': 'plain'}, 201)
        self.assertEqual(handoff['items'][0]['adopted_from']['take_id'], 1)


class DraftTests(ControlledDeskCase):
    def create_two_item_proof(self):
        manuscript = self.post(self.recording, '/manuscripts', {
            'manuscript_id': 'two-items', 'segments': ['A', 'B'], 'breakpoint_positions': [],
        }, 201)
        return self.post(self.recording, '/proofs', {'version_id': manuscript['version_id']}, 201)

    def test_prepare_and_replay(self):
        proof, take = self.start_batch()
        self.post(self.signing, '/controlled-handoffs', {'draft_id': 'D1', 'batch_id': 'B'}, 201)
        self.post(self.signing, '/controlled-handoffs', {'draft_id': 'D1', 'batch_id': 'B'}, 201)
        self.post(self.signing, '/controlled-handoffs', {'draft_id': 'D1', 'batch_id': 'other'}, 409)
        draft = self.get(self.signing, '/controlled-handoffs?draft_id=D1')
        self.assertEqual(draft['status'], 'prepared')
        self.assertEqual(draft['items'][0]['adopted_from']['take_id'], take['take_id'])
        self.assertNotIn('handoff_id', draft)

    def test_dropped_prepare_reply_replays(self):
        self.start_batch()
        self.signing.relay.drop_next_reply('POST', '/controlled-handoffs')
        with self.assertRaises(http.client.RemoteDisconnected):
            self.signing.relay.request('POST', '/controlled-handoffs',
                                       {'draft_id': 'D2', 'batch_id': 'B'})
        status, reply = self.signing.relay.replay_dropped()
        self.assertEqual(status, 201)
        self.assertEqual(reply['status'], 'prepared')
        self.assertEqual(reply['draft_id'], 'D2')

    def test_pending_reads_block_prepare(self):
        proof = self.create_two_item_proof()
        items = proof['items']
        self.post(self.recording, '/controlled-batches', {'batch_id': 'B', 'proof_id': proof['proof_id']}, 201)
        self.post(self.recording, '/readings', {
            'batch_id': 'B', 'proof_id': proof['proof_id'],
            'item_id': items[0]['item_id'], 'text': items[0]['text'],
        }, 201)
        blocked = self.post(self.signing, '/controlled-handoffs', {'draft_id': 'D1', 'batch_id': 'B'}, 409)
        self.assertEqual(blocked['pending_item_ids'], [items[1]['item_id']])
        self.assertNotIn('receipt', blocked)

    def test_issue_and_cancel_are_single_shot(self):
        proof, take = self.start_batch()
        self.post(self.signing, '/controlled-handoffs', {'draft_id': 'D1', 'batch_id': 'B'}, 201)
        issued = self.post(self.signing, '/controlled-handoff-actions',
                           {'request_id': 'R1', 'draft_id': 'D1', 'action': 'issue'}, 201)
        self.assertEqual(issued['items'][0]['adopted_from']['take_id'], take['take_id'])
        stored = self.get(self.signing, f'/handoffs?handoff_id={issued["handoff_id"]}')
        self.assertEqual({k: stored[k] for k in ('items', 'receipt', 'handoff_id')},
                         {k: issued[k] for k in ('items', 'receipt', 'handoff_id')})
        self.post(self.signing, '/controlled-handoff-actions',
                  {'request_id': 'R2', 'draft_id': 'D1', 'action': 'cancel'}, 409)
        replay = self.post(self.signing, '/controlled-handoff-actions',
                           {'request_id': 'R1', 'draft_id': 'D1', 'action': 'issue'}, 201)
        self.assertEqual(replay, issued)

    def test_cancel(self):
        self.start_batch()
        self.post(self.signing, '/controlled-handoffs', {'draft_id': 'D1', 'batch_id': 'B'}, 201)
        cancelled = self.post(self.signing, '/controlled-handoff-actions',
                              {'request_id': 'R1', 'draft_id': 'D1', 'action': 'cancel'}, 201)
        self.assertEqual(cancelled['status'], 'cancelled')
        self.assertEqual(cancelled['draft_id'], 'D1')
        self.assertEqual(self.get(self.signing, '/controlled-handoffs?draft_id=D1')['status'], 'cancelled')
        self.post(self.signing, '/controlled-handoff-actions',
                  {'request_id': 'R9', 'draft_id': 'D1', 'action': 'issue'}, 409)


class RetirementTests(ControlledDeskCase):
    def test_unused_retirement_is_immediate_offline(self):
        _, take = self.start_batch()
        self.signing.stop()
        retired = self.post(self.recording, '/take-retirements',
                            {'request_id': 'R1', 'batch_id': 'B', 'take_id': take['take_id']}, 201)
        self.assertEqual(retired['status'], 'retired')
        self.assertEqual(self.get(self.recording, '/take-retirements?request_id=R1'), retired)
        self.signing.start()

    def test_pending_blocks_until_outcome_reported(self):
        _, take = self.start_batch()
        self.post(self.signing, '/controlled-handoffs', {'draft_id': 'D1', 'batch_id': 'B'}, 201)
        pending = self.post(self.recording, '/take-retirements',
                            {'request_id': 'R1', 'batch_id': 'B', 'take_id': take['take_id']}, 202)
        self.assertEqual(pending['status'], 'pending')
        self.assertEqual(pending['pending_draft_ids'], ['D1'])
        self.signing.stop()
        self.assertEqual(self.get(self.recording, '/take-retirements?request_id=R1')['status'], 'pending')
        self.post(self.recording, '/draft-outcomes',
                  {'request_id': 'X1', 'draft_id': 'D1', 'batch_id': 'B', 'outcome': 'cancelled'}, 201)
        retired = self.post(self.recording, '/take-retirements',
                            {'request_id': 'R1', 'batch_id': 'B', 'take_id': take['take_id']}, 201)
        self.assertEqual(retired['status'], 'retired')
        self.signing.start()

    def test_retired_take_cannot_support_new_draft(self):
        _, take = self.start_batch()
        self.post(self.recording, '/take-retirements',
                  {'request_id': 'R1', 'batch_id': 'B', 'take_id': take['take_id']}, 201)
        self.post(self.signing, '/controlled-handoffs', {'draft_id': 'D1', 'batch_id': 'B'}, 409)
        progress = self.get(self.recording, '/progress?batch_id=B')
        self.assertEqual(progress['takes'][0]['retirement_status'], 'retired')

    def test_late_old_material_cannot_reopen_issue(self):
        _, take = self.start_batch()
        self.post(self.recording, '/take-retirements',
                  {'request_id': 'R1', 'batch_id': 'B', 'take_id': take['take_id']}, 201)
        self.post(self.recording, '/draft-outcomes',
                  {'request_id': 'X1', 'draft_id': 'D1', 'batch_id': 'B', 'outcome': 'issued'}, 404)
        self.post(self.recording, '/retakes', {'batch_id': 'B', 'item_id': 'proof:1:1', 'take_id': 999}, 404)
        self.post(self.signing, '/controlled-handoff-actions',
                  {'request_id': 'X2', 'draft_id': 'D1', 'action': 'issue'}, 404)
        self.assertEqual(self.get(self.recording, '/progress?batch_id=B')['takes'][0]['retirement_status'], 'retired')


class NarrativeTests(ControlledDeskCase):
    """The worked example from TAKE_RETIREMENT.md, plus the surrounding rules."""

    def setUp(self):
        super().setUp()
        self.proof, self.a1 = self.start_batch()
        self.item = self.proof['items'][0]

    def prepare(self, draft_id):
        return self.post(self.signing, '/controlled-handoffs', {'draft_id': draft_id, 'batch_id': 'B'}, 201)

    def act(self, request_id, draft_id, action, status=201):
        return self.post(self.signing, '/controlled-handoff-actions',
                         {'request_id': request_id, 'draft_id': draft_id, 'action': action}, status)

    def drop_prepare(self, draft_id):
        self.signing.relay.drop_next_reply('POST', '/controlled-handoffs')
        with self.assertRaises(http.client.RemoteDisconnected):
            self.signing.relay.request('POST', '/controlled-handoffs',
                                       {'draft_id': draft_id, 'batch_id': 'B'})

    def read_again(self, batch_id, text=None):
        return self.post(self.recording, '/readings', {
            'batch_id': batch_id, 'proof_id': self.proof['proof_id'],
            'item_id': self.item['item_id'], 'text': self.item['text'] if text is None else text,
        }, 201)

    def test_full_retirement_narrative(self):
        self.prepare('D1')
        self.drop_prepare('D2')
        self.act('R-cancel-D1', 'D1', 'cancel')
        pending = self.post(self.recording, '/take-retirements',
                            {'request_id': 'R1', 'batch_id': 'B', 'take_id': self.a1['take_id']}, 202)
        self.assertEqual(pending['status'], 'pending')

        # The recording desk is down; D2 can still be issued from its prepared snapshot.
        self.recording.stop()
        issued = self.act('R-issue-D2', 'D2', 'issue')
        self.assertEqual(issued['items'][0]['adopted_from']['take_id'], self.a1['take_id'])
        self.recording.start()

        # Replaying the dropped prepare and delivering the outcome both lead to retirement.
        replayed = self.signing.relay.replay_dropped()[1]
        self.assertEqual(replayed['status'], 'prepared')
        self.post(self.recording, '/draft-outcomes',
                  {'request_id': 'R-issue-D2', 'draft_id': 'D2', 'batch_id': 'B', 'outcome': 'issued'}, 201)
        self.signing.stop()
        retired = self.post(self.recording, '/take-retirements',
                            {'request_id': 'R1', 'batch_id': 'B', 'take_id': self.a1['take_id']}, 201)
        self.assertEqual(retired['status'], 'retired')
        self.signing.start()

        # Reopen both desks and replay every successful request.
        self.signing.stop(); self.signing.start()
        self.recording.stop(); self.recording.start()
        again = self.act('R-issue-D2', 'D2', 'issue')
        self.assertEqual(again['handoff_id'], issued['handoff_id'])
        self.assertEqual(self.get(self.signing, '/controlled-handoffs?draft_id=D2')['status'], 'issued')
        self.assertEqual(self.get(self.signing, f'/handoffs?handoff_id={issued["handoff_id"]}')['items'],
                         issued['items'])
        self.assertEqual(self.post(self.recording, '/take-retirements',
                                   {'request_id': 'R1', 'batch_id': 'B', 'take_id': self.a1['take_id']},
                                   201), retired)
        # The take and the issued handoff remain readable under their original numbers.
        progress = self.get(self.recording, '/progress?batch_id=B')
        self.assertEqual(progress['takes'][0]['take_id'], self.a1['take_id'])
        self.assertEqual(progress['takes'][0]['retirement_status'], 'retired')
        self.assertEqual(progress['first_takes'][0]['take_id'], self.a1['take_id'])

        # New drafts cannot adopt the retired A1, and old material cannot reopen it.
        self.post(self.signing, '/controlled-handoffs', {'draft_id': 'D3', 'batch_id': 'B'}, 409)
        self.post(self.recording, '/draft-outcomes',
                  {'request_id': 'late', 'draft_id': 'D2', 'batch_id': 'B', 'outcome': 'issued'}, 201)

        # A new take of the same text is adopted under its own take number.
        a2 = self.read_again('B')
        self.assertNotEqual(a2['take_id'], self.a1['take_id'])
        self.post(self.recording, '/retakes',
                  {'batch_id': 'B', 'item_id': self.item['item_id'], 'take_id': a2['take_id']}, 201)
        prepared = self.prepare('D4')
        self.assertEqual(prepared['items'][0]['adopted_from']['take_id'], a2['take_id'])
        self.assertEqual(prepared['items'][0]['adopted_from']['take_no'], a2['take_no'])

    def test_same_take_may_back_several_drafts(self):
        self.prepare('D1')
        self.prepare('D2')
        self.assertEqual(
            self.get(self.signing, '/controlled-handoffs?draft_id=D2')['items'][0]['adopted_from']['take_id'],
            self.a1['take_id'],
        )

    def test_same_text_elsewhere_still_prepares(self):
        other = self.post(self.recording, '/manuscripts', {
            'manuscript_id': 'elsewhere', 'segments': ['A'], 'breakpoint_positions': [],
        }, 201)
        other_proof = self.post(self.recording, '/proofs', {'version_id': other['version_id']}, 201)
        self.post(self.recording, '/controlled-batches',
                  {'batch_id': 'C', 'proof_id': other_proof['proof_id']}, 201)
        other_item = other_proof['items'][0]
        self.post(self.recording, '/readings', {
            'batch_id': 'C', 'proof_id': other_proof['proof_id'],
            'item_id': other_item['item_id'], 'text': other_item['text'],
        }, 201)
        prepared = self.post(self.signing, '/controlled-handoffs', {'draft_id': 'DC', 'batch_id': 'C'}, 201)
        self.assertEqual(prepared['batch_id'], 'C')

    def test_take_from_other_batch_is_rejected(self):
        other = self.post(self.recording, '/manuscripts', {
            'manuscript_id': 'two-shells', 'segments': ['请戴好耳机'], 'breakpoint_positions': [],
        }, 201)
        other_proof = self.post(self.recording, '/proofs', {'version_id': other['version_id']}, 201)
        self.post(self.recording, '/controlled-batches',
                  {'batch_id': 'C', 'proof_id': other_proof['proof_id']}, 201)
        foreign = other_proof['items'][0]
        self.post(self.recording, '/readings', {
            'batch_id': 'C', 'proof_id': other_proof['proof_id'],
            'item_id': foreign['item_id'], 'text': foreign['text'],
        }, 201)
        foreign_take = self.get(self.recording, '/progress?batch_id=C')['takes'][0]
        self.post(self.recording, '/take-retirements',
                  {'request_id': 'R1', 'batch_id': 'B', 'take_id': foreign_take['take_id']}, 409)

    def test_retake_confirmed_after_original_retired(self):
        self.post(self.recording, '/take-retirements',
                  {'request_id': 'R1', 'batch_id': 'B', 'take_id': self.a1['take_id']}, 201)
        fixed = self.read_again('B')
        self.confirm_retake('B', fixed)
        prepared = self.prepare('D4')
        self.assertEqual(prepared['items'][0]['adopted_from']['kind'], 'retake')
        self.assertEqual(prepared['items'][0]['adopted_from']['take_id'], fixed['take_id'])

    def test_retired_original_cannot_be_confirmed_as_retake(self):
        self.post(self.recording, '/take-retirements',
                  {'request_id': 'R1', 'batch_id': 'B', 'take_id': self.a1['take_id']}, 201)
        self.post(self.recording, '/retakes',
                  {'batch_id': 'B', 'item_id': self.item['item_id'], 'take_id': self.a1['take_id']},
                  422)
        self.post(self.recording, '/retakes',
                  {'batch_id': 'B', 'item_id': self.item['item_id'], 'take_id': 999}, 404)

    def confirm_retake(self, batch_id, take):
        self.post(self.recording, '/retakes',
                  {'batch_id': batch_id, 'item_id': take['item_id'], 'take_id': take['take_id']}, 201)

    def test_retirement_survives_both_desks_reopening(self):
        self.post(self.recording, '/take-retirements',
                  {'request_id': 'R1', 'batch_id': 'B', 'take_id': self.a1['take_id']}, 201)
        self.recording.stop(); self.recording.start()
        self.signing.stop(); self.signing.start()
        self.assertEqual(self.get(self.recording, '/take-retirements?request_id=R1')['status'], 'retired')
        progress = self.get(self.recording, '/progress?batch_id=B')
        self.assertEqual(progress['takes'][0]['retirement_status'], 'retired')
        self.assertEqual(progress['first_takes'][0]['take_id'], self.a1['take_id'])
        self.post(self.recording, '/take-retirements',
                  {'request_id': 'R1', 'batch_id': 'B', 'take_id': self.a1['take_id']}, 201)

    def test_requests_while_peer_down_are_resumable(self):
        self.prepare('D1')
        self.signing.stop()
        self.post(self.recording, '/take-retirements',
                  {'request_id': 'R1', 'batch_id': 'B', 'take_id': self.a1['take_id']}, 202)
        self.signing.start()
        self.post(self.recording, '/draft-outcomes',
                  {'request_id': 'X1', 'draft_id': 'D1', 'batch_id': 'B', 'outcome': 'cancelled'}, 201)
        retired = self.post(self.recording, '/take-retirements',
                            {'request_id': 'R1', 'batch_id': 'B', 'take_id': self.a1['take_id']}, 201)
        self.assertEqual(retired['status'], 'retired')

    def test_conflicting_retirement_request(self):
        self.post(self.recording, '/take-retirements',
                  {'request_id': 'R1', 'batch_id': 'B', 'take_id': self.a1['take_id']}, 201)
        self.post(self.recording, '/take-retirements',
                  {'request_id': 'R1', 'batch_id': 'B', 'take_id': self.a1['take_id'] + 1}, 409)
        self.post(self.recording, '/take-retirements',
                  {'request_id': 'R2', 'batch_id': 'B', 'take_id': self.a1['take_id']}, 409)


class ConflictTests(ControlledDeskCase):
    def test_cross_batch_take_is_rejected(self):
        proof, take = self.start_batch('B')
        manuscript = self.post(self.recording, '/manuscripts', {
            'manuscript_id': 'second', 'segments': ['请戴好耳机'], 'breakpoint_positions': [],
        }, 201)
        second = self.post(self.recording, '/proofs', {'version_id': manuscript['version_id']}, 201)
        self.post(self.recording, '/controlled-batches',
                  {'batch_id': 'C', 'proof_id': second['proof_id']}, 201)
        item = second['items'][0]
        self.post(self.recording, '/readings', {
            'batch_id': 'C', 'proof_id': second['proof_id'], 'item_id': item['item_id'], 'text': item['text'],
        }, 201)
        foreign = self.get(self.recording, '/progress?batch_id=C')['takes'][0]['take_id']
        self.post(self.recording, '/take-retirements',
                  {'request_id': 'R1', 'batch_id': 'B', 'take_id': foreign}, 409)
        self.post(self.signing, '/controlled-handoffs', {'draft_id': 'DC', 'batch_id': 'C'}, 201)

    def test_unknown_and_invalid_references(self):
        self.post(self.recording, '/take-retirements',
                  {'request_id': 'R1', 'batch_id': 'nope', 'take_id': 1}, 404)
        self.post(self.recording, '/take-retirements',
                  {'request_id': 'R2', 'batch_id': 'B', 'take_id': 999}, 404)
        self.post(self.signing, '/controlled-handoffs', {'draft_id': '', 'batch_id': 'B'}, 400)
        self.post(self.signing, '/controlled-handoff-actions',
                  {'request_id': 'R3', 'draft_id': 'missing', 'action': 'issue'}, 404)
        self.post(self.signing, '/controlled-handoff-actions',
                  {'request_id': 'R4', 'draft_id': 'missing', 'action': 'bogus'}, 400)

    def test_peer_down_returns_service_unavailable(self):
        self.recording.stop()
        self.post(self.signing, '/controlled-handoffs', {'draft_id': 'D1', 'batch_id': 'B'}, 503)
        self.recording.start()


if __name__ == '__main__':
    unittest.main()
