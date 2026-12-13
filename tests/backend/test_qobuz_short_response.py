"""Confirmation-only HTTP early-EOF recovery and untouched sibling files (#147)."""
import asyncio
import copy
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import download as d
from quality_recovery import assess_short_response, _file_hash

MID = {'codec': 'flac', 'bit_depth': 24, 'sample_rate': 96000}
LOW = {'codec': 'flac', 'bit_depth': 16, 'sample_rate': 44100}


def attempts(**changes):
    row = dict(variant=MID, fault_class='truncation_unknown', early_eof=True, partial_bytes=1,
        stage='original', postprocess_untouched=True, http_status=200, content_encoding='identity',
        mime='audio/flac', declared_bytes=106888629, received_bytes=0, transfer_complete=False)
    row.update(changes)
    return [dict(row, attempt_id=str(index)) for index in range(3)]


class ShortResponsePolicyTests(unittest.TestCase):
    def test_one_byte_and_empty_response_are_confirmation_only(self):
        for partial in (0, 1, 1024, 131071):
            with self.subTest(partial=partial):
                result = assess_short_response(attempts(partial_bytes=partial))
                self.assertEqual(result, {'eligible': True, 'reason_code': 'repeated_short_response', 'mode': 'confirmation'})

    def test_minimum_independent_automatic_requests_not_manual_retries(self):
        for count in (0, 1, 2): self.assertFalse(assess_short_response(attempts()[:count])['eligible'])
        duplicate = attempts(); duplicate[2]['attempt_id'] = duplicate[0]['attempt_id']
        self.assertFalse(assess_short_response(duplicate)['eligible'])
        missing = attempts(); missing[1]['attempt_id'] = None
        self.assertFalse(assess_short_response(missing)['eligible'])
        self.assertFalse(assess_short_response(attempts(), automatic_used=True)['eligible'])

    def test_unknown_http_network_disk_and_postprocessing_facts_cannot_offer(self):
        changes = [
            {'fault_class': fault} for fault in ('network', 'http', 'auth', 'permission', 'io', 'tool', 'cancelled', 'conversion')]
        changes.extend([{'early_eof': False}, {'early_eof': None}, {'postprocess_untouched': False}, {'stage': 'tagging'},
            {'content_encoding': 'gzip'}, {'transfer_complete': True}, {'mime': 'text/html'}, {'mime': 'application/json'},
            {'variant': {'codec': 'alac', 'bit_depth': 24, 'sample_rate': 96000}}, {'variant': None}])
        changes.extend({'http_status': value} for value in (None, 206, 403, 404, 429, 500, 503))
        for change in changes:
            with self.subTest(change=change):self.assertFalse(assess_short_response(attempts(**change))['eligible'])

    def test_length_count_and_type_boundaries(self):
        for field, values in [('declared_bytes', (None, 0, -1, True, '106888629', 1)),
                ('received_bytes', (None, -1, True, '0', 131072)),
                ('partial_bytes', (None, -1, True, '1', 131072))]:
            for value in values:
                with self.subTest(field=field, value=value):
                    self.assertFalse(assess_short_response(attempts(**{field:value}))['eligible'])
        self.assertFalse(assess_short_response(attempts(declared_bytes=2, received_bytes=1, partial_bytes=1))['eligible'])

    def test_mixed_quality_length_and_error_records_never_combine(self):
        for field, value in [('declared_bytes', 100), ('variant', LOW), ('fault_class', 'network')]:
            rows = attempts(); rows[1][field] = value
            with self.subTest(field=field):self.assertFalse(assess_short_response(rows)['eligible'])

    def test_later_success_or_different_failure_clears_three_record_window(self):
        rows=attempts()+[dict(attempts()[0],attempt_id='four',transfer_complete=True)]
        self.assertFalse(assess_short_response(rows)['eligible'])
        rows=attempts(fault_class='network')+attempts()
        self.assertTrue(assess_short_response(rows)['eligible'])


class RetainedSiblingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name); self.path=self.root/'good.flac';self.path.write_bytes(b'known verified fixture')
        signature=d._file_signature(str(self.path))
        self.item={'item_id':'a','download_root':str(self.root),'track_map':{str(self.path):'1'},
            '_path_keys':{str(self.path):'a:1'},'_path_titles':{str(self.path):'Good'},'_path_variants':{str(self.path):MID},
            'verification_results':{str(self.path):{'verified':True,'signature':signature,'method':'flac_crc_duration'}},
            'transfer_complete':{str(self.path):True}}

    def snapshot(self):return d._retained_qobuz_files(self.item, {'a:2':{}})

    async def test_verified_sibling_is_skipped_without_resolve_and_restored_to_file_manifest(self):
        saved=self.snapshot(); new={'item_id':'a','download_root':str(self.root),'_retained_qobuz':saved,'_recovery_overrides':{'a:2':{}}}
        d._restore_retained_qobuz(new)
        pending=SimpleNamespace(id='1',resolve=AsyncMock())
        self.assertIsNone(await d._OccurrencePending(pending,'a:1',new).resolve())
        pending.resolve.assert_not_awaited()
        self.assertNotIn('written_files',new)
        self.assertEqual(new['track_map'],{str(self.path):'1'})
        self.assertEqual(new['completed_occurrences'],[{'id':'1','path':str(self.path)}])

    async def test_other_unselected_failures_are_not_silently_retried(self):
        pending=SimpleNamespace(id='3',resolve=AsyncMock())
        new={'_retained_qobuz':{},'_recovery_overrides':{'a:2':{}}}
        self.assertIsNone(await d._OccurrencePending(pending,'a:3',new).resolve())
        pending.resolve.assert_not_awaited()

    def test_modified_missing_and_symlinked_files_are_not_trusted_or_deleted(self):
        saved=self.snapshot(); self.path.write_bytes(b'edited by the user')
        new={'download_root':str(self.root),'_retained_qobuz':saved}
        with self.assertRaises(d.HTTPException):d._restore_retained_qobuz(new)
        self.assertEqual(self.path.read_bytes(),b'edited by the user')
        self.path.unlink()
        with self.assertRaises(d.HTTPException):d._restore_retained_qobuz(new)
        target=self.root/'other';target.write_bytes(b'keep')
        try:self.path.symlink_to(target)
        except OSError: return  # Windows without symlink privilege still checks edited/deleted files.
        with self.assertRaises(d.HTTPException):d._restore_retained_qobuz(new)
        self.assertEqual(target.read_bytes(),b'keep')

    def test_metadata_signature_change_and_unverified_file_exclude_reuse(self):
        self.item['verification_results'][str(self.path)]['verified']=False
        self.assertEqual(self.snapshot(),{})
        self.item['verification_results'][str(self.path)]['verified']=True
        self.path.write_bytes(b'changed')
        with self.assertRaises(d.HTTPException):self.snapshot()

    async def test_cancel_cleanup_does_not_delete_retained_siblings(self):
        new={'item_id':'a','download_root':str(self.root),'_retained_qobuz':self.snapshot(),
            'written_files':set(),'task_folders':[str(self.root)]}
        await asyncio.to_thread(d._cleanup_partial,new)
        self.assertTrue(self.path.is_file())
        self.assertEqual(self.path.read_bytes(),b'known verified fixture')

    async def test_changed_catalog_occurrence_id_is_not_skipped(self):
        pending=SimpleNamespace(id='99',resolve=AsyncMock())
        new={'_retained_qobuz':self.snapshot()}
        with self.assertRaises(d.HTTPException):await d._OccurrencePending(pending,'a:1',new).resolve()
        pending.resolve.assert_not_awaited()

    async def test_confirmed_failure_disables_the_previous_offer_and_cannot_cascade(self):
        context={'id':'7','decision':{'eligible':True}}
        item={'_recovery_overrides':{'a:2':{}},'_recovery_context':{'a:2':context}}
        self.assertEqual(await d._finish_qobuz_recovery(item, [], None, None, None, {}),[])
        self.assertFalse(item['recovery']['eligible'])
        self.assertFalse(context['decision']['eligible'])

    async def test_skipped_sibling_is_not_accepted_when_file_hash_changes_with_same_size(self):
        saved=self.snapshot(); record=saved['a:1']
        # Even a spoofed stat snapshot cannot make changed bytes trustworthy.
        original=self.path.read_bytes(); self.path.write_bytes(b'x'*len(original))
        with patch.object(d, '_file_signature', return_value=record['signature']), \
                patch.object(d, '_completed_content_hash', return_value=_file_hash(self.path)):
            with self.assertRaises(d.HTTPException):d._restore_retained_qobuz({'download_root':str(self.root),'_retained_qobuz':saved})
        self.assertEqual(self.path.read_bytes(),b'x'*len(original))

    async def test_non_selected_original_failures_still_prevent_false_album_completion(self):
        new={'download_root':str(self.root),'_retained_qobuz':self.snapshot(),'written_files':set(),
            'completed_occurrences':[{'id':'1','path':str(self.path)}], 'catalog_occurrence_ids':['1','2','3']}
        with self.assertRaises(d._IncompleteCollectionError):d._require_complete_collection(new,SimpleNamespace(tracks=[]))
        self.assertEqual(new['completed_track_count'],1)
        self.assertEqual({row['id'] for row in new['missing_tracks']},{'2','3'})

    async def test_completed_snapshot_includes_retained_file_without_claiming_it_for_cancellation(self):
        new={'download_root':str(self.root),'_retained_qobuz':self.snapshot(),'written_files':set()}
        await asyncio.to_thread(d._completed_snapshot,new)
        self.assertIn(str(self.path),new['completed_files'])
        self.assertFalse(new['written_files'])
        await asyncio.to_thread(d._cleanup_partial,new)
        self.assertTrue(self.path.exists())
