"""Windows destination limits and publication transaction boundaries (#148)."""
import errno
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import apple_provider as a
from apple_download_diagnostics import download_diagnostic


def units(value):
    return len(str(value).encode('utf-16-le')) // 2


class InitialRegressionTests(unittest.TestCase):
    def test_windows_full_destination_is_bounded_not_just_each_component(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(a.sys, 'platform', 'win32'):
            p = a.output_path(Path(tmp), {'artistName': 'Artist '+ 'A'*140, 'albumName': 'Edition '+ 'B'*140,
                'name': 'Concerto '+ 'C'*150, 'trackNumber': 1},
                {'folder_format': '{artist} - {title}', 'track_format': '{tracknumber:02d} - {title}'},
                '.m4a', {'sample_rate': 192000, 'bit_depth': 24}, disc_number=2)
            self.assertLessEqual(units(p), 240)

    def test_source_missing_publication_is_identified_without_exporting_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); backup=root/'backup';backup.mkdir()
            with self.assertRaises(Exception) as raised:
                a._publish([(root/'private-source.m4a',root/'album/song.m4a')],root,backup)
            report=download_diagnostic(raised.exception,stage='publication')
            self.assertEqual(report['output']['operation'],'source_check')
            self.assertEqual(report['reason'],'source_missing')
            self.assertNotIn('private-source',json.dumps(report))


class PathBudgetTests(unittest.TestCase):
    def path(self, root, *, artist='Artist', album='Album', title='Song', disc=None, extension='.m4a', folders='{artist}/{title}'):
        return a.output_path(root, {'artistName':artist,'albumName':album,'name':title,'trackNumber':1},
            {'folder_format':folders,'track_format':'{tracknumber:02d} - {title}'},extension,
            {'sample_rate':192000,'bit_depth':24},disc_number=disc)

    def test_normal_names_and_root_are_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(a.sys,'platform','win32'):
            root=Path(tmp)
            path=self.path(root)
            self.assertEqual(path.relative_to(root).as_posix(),'Artist/Album/01 - Song.m4a')

    def test_long_unicode_paths_have_no_broken_surrogates_and_keep_extension(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(a.sys,'platform','win32'):
            root=Path(tmp)
            for extension in ('.m4a','.flac'):
                path=self.path(root,artist='演奏家🎻'*30,album='再版专辑🎹'*50,title='協奏曲🎵'*50,extension=extension)
                self.assertLessEqual(units(path),224)
                self.assertTrue(all(units(part)<=255 for part in path.parts))
                str(path).encode('utf-16-le')
                self.assertEqual(path.suffix,extension)
                path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(b'path-fixture')
                self.assertEqual(path.read_bytes(),b'path-fixture')

    def test_album_parent_is_stable_across_track_lengths_and_disc_digits(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(a.sys,'platform','win32'):
            root=Path(tmp);album='Vivaldi - '+ 'B'*300
            paths=[self.path(root,album=album,title=title,disc=disc) for title in ('Short','C'*300) for disc in (1,10,10000)]
            self.assertEqual(len({p.parent.parent for p in paths}),1)
            self.assertEqual({p.parent.name for p in paths},{'CD1','CD10','CD10000'})
            self.assertTrue(all(units(p)<=224 for p in paths))

    def test_artist_parent_is_stable_across_album_lengths(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(a.sys,'platform','win32'):
            root=Path(tmp)
            paths=[self.path(root,artist='A'*300,album=album,title='T'*300) for album in ('Short','B'*400)]
            self.assertEqual(paths[0].parent.parent,paths[1].parent.parent)
            self.assertNotEqual(paths[0].parent,paths[1].parent)

    def test_names_that_differ_after_the_old_component_cutoff_stay_distinct(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(a.sys,'platform','win32'):
            root=Path(tmp)
            first=self.path(root,album='A'*240+'one',title='T'*240+'one')
            second=self.path(root,album='A'*240+'two',title='T'*240+'two')
            self.assertNotEqual(first.parent,second.parent)
            self.assertNotEqual(first.name,second.name)
            self.assertEqual(first,self.path(root,album='A'*240+'one',title='T'*240+'one'))

    def test_collision_suffix_still_fits_the_full_path_limit(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(a.sys,'platform','win32'):
            path=self.path(Path(tmp),album='B'*300,title='T'*300,disc=10000)
            duplicate=path.with_name(path.stem+' [20000]'+path.suffix)
            self.assertLessEqual(units(duplicate),240)
            duplicate.parent.mkdir(parents=True,exist_ok=True);duplicate.write_bytes(b'collision-fixture')
            self.assertEqual(duplicate.read_bytes(),b'collision-fixture')

    def test_root_too_deep_has_a_specific_safe_failure(self):
        from apple_music import AppleMusicError
        with tempfile.TemporaryDirectory() as tmp, patch.object(a.sys,'platform','win32'):
            root=Path(tmp)/('private-root-'+'R'*180)
            with self.assertRaises(AppleMusicError) as raised:self.path(root)
            self.assertEqual(raised.exception.code,'output_path_too_long')
            report=download_diagnostic(raised.exception,stage='output')
            self.assertEqual(report['reason'],'path_too_long')
            self.assertEqual(report['output']['operation'],'root_check')
            self.assertGreater(report['output']['root_units'],report['output']['root_limit_units'])
            self.assertNotIn('private-root',json.dumps(report))
            self.assertFalse(root.exists())

    def test_excessive_folder_levels_fail_before_creating_output(self):
        from apple_music import AppleMusicError
        with tempfile.TemporaryDirectory() as tmp, patch.object(a.sys,'platform','win32'):
            root=Path(tmp)
            with self.assertRaises(AppleMusicError) as raised:
                self.path(root,folders='/'.join(['{artist}']*40))
            self.assertEqual(raised.exception.code,'output_path_too_long')
            self.assertEqual(list(root.iterdir()),[])

    def test_non_windows_names_are_not_changed_by_the_windows_budget(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(a.sys,'platform','darwin'):
            path=self.path(Path(tmp),artist='A'*140,album='B'*140,title='T'*140)
            self.assertEqual(path.parent.name,'B'*140)
            self.assertEqual(path.name,'01 - '+'T'*140+'.m4a')

    def test_root_only_file_template_and_short_opaque_name(self):
        from apple_output import shorten_component
        with tempfile.TemporaryDirectory() as tmp, patch.object(a.sys,'platform','win32'):
            root=Path(tmp);p=self.path(root,title='T'*300,folders='')
            self.assertEqual(p.parent,root);self.assertLessEqual(units(p),224)
            shortened=shorten_component('😀'*100,12)
            self.assertLessEqual(units(shortened),12)
            shortened.encode('utf-16-le')


class TransactionBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.stage=self.root/'stage';self.stage.mkdir()
        self.backup=self.stage/'backup';self.backup.mkdir()
        self.one=self.stage/'one';self.one.write_bytes(b'new-one')
        self.two=self.stage/'two';self.two.write_bytes(b'new-two')
        self.dest=self.root/'one.m4a';self.dest.write_bytes(b'old-one')
        self.target=self.root/'Album'/'two.m4a'

    def test_successful_publication_and_generator_input(self):
        paths=a._publish(iter([(self.one,self.dest),(self.two,self.target)]),self.root,self.backup)
        self.assertEqual(paths,[str(self.dest),str(self.target)])
        self.assertEqual(self.dest.read_bytes(),b'new-one')
        self.assertEqual(self.target.read_bytes(),b'new-two')

    def test_missing_second_source_never_moves_the_first_original(self):
        self.two.unlink()
        with patch.object(a.os,'replace',wraps=os.replace) as replace,self.assertRaises(Exception) as raised:
            a._publish([(self.one,self.dest),(self.two,self.target)],self.root,self.backup)
        replace.assert_not_called();self.assertEqual(self.dest.read_bytes(),b'old-one')
        report=download_diagnostic(raised.exception,stage='publication')
        self.assertEqual(report['output']['operation'],'source_check')
        self.assertEqual(report['output']['rollback'],'not_needed')

    def test_source_removed_after_validation_restores_the_existing_file(self):
        original=os.replace
        def replace(source,target):
            if source==self.one:
                self.one.unlink();raise FileNotFoundError(errno.ENOENT,'private-source',str(source))
            return original(source,target)
        with patch.object(a.os,'replace',side_effect=replace),self.assertRaises(Exception) as raised:
            a._publish([(self.one,self.dest)],self.root,self.backup)
        self.assertEqual(self.dest.read_bytes(),b'old-one')
        self.assertEqual(raised.exception.code,'output_source_missing')
        report=download_diagnostic(raised.exception,stage='publication')
        self.assertEqual(report['output']['rollback'],'completed')
        self.assertNotIn('private-source',json.dumps(report))

    def test_target_removed_during_replace_is_not_called_a_source_failure(self):
        original=os.replace
        def replace(source,target):
            if source==self.two:
                target.parent.rmdir();raise FileNotFoundError(errno.ENOENT,'private-target',str(target))
            return original(source,target)
        with patch.object(a.os,'replace',side_effect=replace),self.assertRaises(Exception) as raised:
            a._publish([(self.two,self.target)],self.root,self.backup)
        self.assertEqual(raised.exception.code,'output_destination_missing')
        report=download_diagnostic(raised.exception,stage='publication')
        self.assertTrue(report['output']['source_exists']);self.assertFalse(report['output']['parent_exists'])

    def test_unknown_enoent_with_both_paths_present_stays_generic(self):
        self.target.parent.mkdir()
        with patch.object(a.os,'replace',side_effect=FileNotFoundError(errno.ENOENT,'private')),self.assertRaises(FileNotFoundError) as raised:
            a._publish([(self.two,self.target)],self.root,self.backup)
        report=download_diagnostic(raised.exception,stage='publication')
        self.assertEqual(report['reason'],'io')
        self.assertEqual(report['output']['operation'],'replace')

    def test_win32_path_error_is_exported_not_raw_message(self):
        error=FileNotFoundError(errno.ENOENT,'private-long-path');error.winerror=206
        with patch.object(a.os,'replace',side_effect=error),self.assertRaises(Exception) as raised:
            a._publish([(self.two,self.target)],self.root,self.backup)
        self.assertEqual(raised.exception.code,'output_path_too_long')
        report=download_diagnostic(raised.exception,stage='publication')
        self.assertEqual(report['reason'],'path_too_long')
        self.assertEqual(report['exceptions'][1]['winerror'],206)
        self.assertNotIn('private-long-path',json.dumps(report))

    def test_permission_during_backup_does_not_remove_the_old_output(self):
        error=PermissionError(errno.EACCES,'private');error.winerror=32
        with patch.object(a.os,'replace',side_effect=error),self.assertRaises(PermissionError) as raised:
            a._publish([(self.one,self.dest)],self.root,self.backup)
        self.assertEqual(self.dest.read_bytes(),b'old-one')
        report=download_diagnostic(raised.exception,stage='publication')
        self.assertEqual(report['reason'],'permission');self.assertEqual(report['output']['operation'],'backup')
        self.assertEqual(report['exceptions'][0]['winerror'],32)

    def test_a_second_file_failure_restores_originals_and_removes_only_new_dirs(self):
        original=os.replace
        def replace(source,target):
            if source==self.two:raise OSError(errno.EIO,'private')
            return original(source,target)
        keep=self.root/'keep';keep.mkdir();(keep/'user.keep').write_bytes(b'preserve')
        with patch.object(a.os,'replace',side_effect=replace),self.assertRaises(OSError) as raised:
            a._publish([(self.one,self.dest),(self.two,self.target)],self.root,self.backup)
        self.assertEqual(self.dest.read_bytes(),b'old-one');self.assertFalse(self.target.parent.exists())
        self.assertEqual((keep/'user.keep').read_bytes(),b'preserve')
        self.assertEqual(download_diagnostic(raised.exception)['output']['rollback'],'completed')

    def test_rollback_failure_preserves_the_original_backup_and_primary_error(self):
        from apple_output import PublicationWorkspace
        original=os.replace; workspace=PublicationWorkspace(self.root)
        primary=PermissionError(errno.EACCES,'private-primary');primary.winerror=5
        def replace(source,target):
            if source==self.two:raise primary
            if source==workspace.path/'backups'/'0':raise PermissionError(errno.EACCES,'private-rollback')
            return original(source,target)
        with self.assertRaises(PermissionError) as raised:
            with workspace:
                backups=workspace.path/'backups';backups.mkdir()
                with patch.object(a.os,'replace',side_effect=replace):
                    a._publish([(self.one,self.dest),(self.two,self.target)],self.root,backups,retain_backups=workspace.retain)
        self.assertIs(raised.exception,primary);self.assertTrue(workspace.retained)
        self.assertEqual((workspace.path/'backups/0').read_bytes(),b'old-one')
        self.assertEqual(self.dest.read_bytes(),b'new-one')
        self.assertTrue((workspace.path/'publication-recovery.json').is_file())
        report=download_diagnostic(raised.exception,stage='publication')
        self.assertTrue(report['output']['backups_retained']);self.assertEqual(report['output']['rollback'],'failed')
        self.assertEqual(report['exceptions'][0]['winerror'],5)
        self.assertNotIn('private',json.dumps(report))

    def test_cleanup_failure_does_not_mask_the_missing_source(self):
        from apple_output import PublicationWorkspace
        workspace=PublicationWorkspace(self.root)
        original=__import__('shutil').rmtree
        def remove(path,*args,**kwargs):
            if Path(path)==workspace.path:raise PermissionError('private-cleanup')
            return original(path,*args,**kwargs)
        with self.assertRaises(Exception) as raised:
            with patch('apple_output.shutil.rmtree',side_effect=remove),workspace:
                backups=workspace.path/'backups';backups.mkdir()
                a._publish([(workspace.path/'missing',self.target)],self.root,backups,retain_backups=workspace.retain)
        self.assertEqual(raised.exception.code,'output_source_missing')
        self.assertTrue(download_diagnostic(raised.exception)['output']['cleanup_failed'])
        self.assertTrue(workspace.retained)

    def test_successful_workspace_is_removed(self):
        from apple_output import PublicationWorkspace
        with PublicationWorkspace(self.root) as workspace:
            (workspace.path/'leftover').write_bytes(b'fixture')
        self.assertFalse(workspace.path.exists())

    def test_directory_destination_remains_untouched(self):
        self.target.mkdir(parents=True);keep=self.target/'user.keep';keep.write_bytes(b'preserve')
        with self.assertRaises(Exception) as raised:
            a._publish([(self.two,self.target)],self.root,self.backup)
        self.assertEqual(raised.exception.code,'unsafe_path')
        self.assertEqual(keep.read_bytes(),b'preserve')


class OutputDiagnosticBoundaryTests(unittest.TestCase):
    def test_unknown_output_fields_and_invalid_numeric_types_are_filtered(self):
        from apple_download_diagnostics import sanitize_diagnostic
        for value in (-1,1000001,True,1.5,{},[],'private'):
            report=sanitize_diagnostic({'stage':'publication','output':{'operation':value,'path_units':value,
                'source_exists':value,'secret':'private'},'exceptions':[{'type':'OSError','winerror':value}]})
            self.assertNotIn('private',json.dumps(report))
            self.assertNotIn('winerror',report['exceptions'][0])
            if type(value) is not bool:self.assertNotIn('source_exists',report.get('output',{}))

    def test_legacy_enoent_is_not_reinterpreted_as_long_path(self):
        error=FileNotFoundError(errno.ENOENT,'private')
        report=download_diagnostic(error,stage='publication')
        self.assertEqual(report['reason'],'io');self.assertNotIn('output',report)
        self.assertEqual(report['exceptions'][0]['system_error'],'ENOENT')

    def test_explicit_os_path_length_error_has_actionable_code(self):
        from apple_music import public_error
        for number,winerror in ((errno.ENAMETOOLONG,None),(errno.ENOENT,206)):
            error=OSError(number,'private')
            if winerror is not None:error.winerror=winerror
            self.assertEqual(public_error(error)['code'],'output_path_too_long')
            self.assertEqual(download_diagnostic(error)['reason'],'path_too_long')


class ExtraTransactionEdges(unittest.TestCase):
    def test_rollback_continues_after_one_restore_fails(self):
        from apple_output import PublicationWorkspace
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);one=root/'one.m4a';two=root/'two.m4a'
            one.write_bytes(b'old-one');two.write_bytes(b'old-two')
            workspace=PublicationWorkspace(root);original=os.replace
            with self.assertRaises(OSError) as raised:
                with workspace:
                    backup=workspace.path/'backups';backup.mkdir()
                    src=[]
                    for i in range(3):
                        p=workspace.path/str(i);p.write_bytes(b'new');src.append(p)
                    def replace(source,target):
                        if source==src[2]:raise OSError(errno.EIO,'primary')
                        if source==backup/'1':raise OSError(errno.EACCES,'secondary')
                        return original(source,target)
                    with patch.object(a.os,'replace',side_effect=replace):
                        a._publish([(src[0],one),(src[1],two),(src[2],root/'third.m4a')],root,backup,retain_backups=workspace.retain)
            self.assertEqual(one.read_bytes(),b'old-one')
            self.assertEqual((workspace.path/'backups/1').read_bytes(),b'old-two')
            self.assertEqual(download_diagnostic(raised.exception)['exceptions'][0]['system_error'],'EIO')

    def test_successful_publication_is_not_failed_by_temporary_cleanup(self):
        from apple_output import PublicationWorkspace
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);workspace=PublicationWorkspace(root)
            with workspace:
                backup=workspace.path/'backups';backup.mkdir()
                source=workspace.path/'new';source.write_bytes(b'verified')
                result=a._publish([(source,root/'done.m4a')],root,backup,retain_backups=workspace.retain)
                # Keep this patch through __exit__, not through root-fixture cleanup.
                cleanup=patch('apple_output.shutil.rmtree',side_effect=PermissionError('fixture'))
                cleanup.start()
            cleanup.stop()
            self.assertTrue(workspace.cleanup_failed);self.assertEqual(result,[str(root/'done.m4a')])
            self.assertEqual((root/'done.m4a').read_bytes(),b'verified')

    def test_missing_workspace_root_is_a_destination_failure(self):
        from apple_output import PublicationWorkspace
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/'missing'
            with self.assertRaises(Exception) as raised:
                with PublicationWorkspace(root):self.fail('unavailable root')
            self.assertEqual(raised.exception.code,'output_destination_missing')
            self.assertEqual(download_diagnostic(raised.exception)['output']['operation'],'mkdir')

    def test_missing_backup_parent_does_not_claim_the_verified_audio_disappeared(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);source=root/'new';source.write_bytes(b'verified');dest=root/'old.m4a';dest.write_bytes(b'original')
            with self.assertRaises(Exception) as raised:
                a._publish([(source,dest)],root,root/'missing-backups')
            self.assertEqual(raised.exception.code,'output_destination_missing')
            self.assertEqual(download_diagnostic(raised.exception)['output']['operation'],'backup')
            self.assertEqual(dest.read_bytes(),b'original')


class EarlyValidationTests(unittest.IsolatedAsyncioTestCase):
    async def test_too_long_root_is_rejected_before_any_catalog_or_transfer_request(self):
        import asyncio
        from unittest.mock import AsyncMock
        provider=a.AppleMusicProvider()
        with tempfile.TemporaryDirectory() as tmp, patch.object(a.sys,'platform','win32'), \
                patch.object(provider,'_track_records',new=AsyncMock()) as catalog, \
                patch.object(provider,'_download_song',new=AsyncMock()) as transfer:
            try:
                with self.assertRaises(Exception) as raised:
                    await provider.download_item({'item_id':'apple_music:track:1','quality':2},
                        {'download_folder':str(Path(tmp)/('R'*200))},asyncio.Event(),asyncio.Event())
                self.assertEqual(raised.exception.code,'output_path_too_long')
                catalog.assert_not_awaited();transfer.assert_not_awaited()
            finally:
                await provider.close()


class DestinationRecheckTests(unittest.TestCase):
    def test_destination_escape_after_preflight_is_blocked_before_second_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);stage=root/'stage';stage.mkdir();backup=stage/'backups';backup.mkdir()
            first=stage/'one';first.write_bytes(b'one');second=stage/'two';second.write_bytes(b'two')
            one=root/'one.m4a';one.write_bytes(b'old');two=root/'two.m4a'
            moved=False;resolve=Path.resolve;replace=os.replace
            def resolving(path,*args,**kwargs):
                if path==two and moved:return root.parent/'outside-fixture'
                return resolve(path,*args,**kwargs)
            def replacing(source,target):
                nonlocal moved
                result=replace(source,target)
                if source==first:moved=True
                return result
            with patch.object(Path,'resolve',resolving),patch.object(a.os,'replace',side_effect=replacing),self.assertRaises(Exception) as raised:
                a._publish([(first,one),(second,two)],root,backup)
            self.assertEqual(raised.exception.code,'unsafe_path')
            self.assertEqual(one.read_bytes(),b'old');self.assertTrue(second.exists());self.assertFalse(two.exists())

    def test_changed_workspace_is_never_recursively_deleted(self):
        from apple_output import PublicationWorkspace
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);workspace=PublicationWorkspace(root)
            with workspace:
                original=workspace.path
                original.rename(root/'retained-original')
                original.mkdir();(original/'foreign.keep').write_bytes(b'keep')
            self.assertTrue(workspace.cleanup_failed)
            self.assertEqual((original/'foreign.keep').read_bytes(),b'keep')
