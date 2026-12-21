"""Custom folder/filename fields, persistence and exact preset migration (#140)."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi import FastAPI
import httpx
import auth
import config_api
from naming_templates import migrate_preset, validate_template
from streamrip.config import Config
from apple_provider import output_path
from test_metadata import metadata


class NamingTemplateTests(unittest.TestCase):
    def test_ui_native_roundtrip_retains_quality_fields_and_literals(self):
        for kind, value in [('folder', '{artist} - {album} ({year}) [{bit_depth}bit-{sampling_rate}kHz]'),
                            ('file', '{track:02d} - {artist} - {title} [{bit_depth}bit-{sampling_rate}kHz]')]:
            with self.subTest(kind=kind):
                self.assertEqual(config_api.native_to_ui(config_api.ui_to_native(value, kind), kind), value)
                self.assertEqual(validate_template(value, kind), value)

    def test_validation_rejects_unsupported_fields_and_unsafe_folder_paths(self):
        for value in ['{unknown}', '{artist.__class__}', '{artist[0]}', '{artist!r}', '{track:999d}', '{', '}', '{}', '', 'literal only', '\x00{album}', 'x'*1025]:
            for kind in ('folder','file'):
                with self.subTest(value=value,kind=kind), self.assertRaises(ValueError): validate_template(value,kind)
        for value in ['/{album}', '\\{album}', 'C:/{album}', 'C:\\{album}', '../{album}', '{artist}/../{album}', '{artist}/./{album}']:
            with self.subTest(value=value), self.assertRaises(ValueError): validate_template(value,'folder')
        with self.assertRaises(ValueError): validate_template(123,'folder')

    def test_folder_tokens_reject_track_specific_fields_and_allow_safe_nesting(self):
        for field in ['track','tracknumber','composer','discnumber']:
            with self.subTest(field=field), self.assertRaises(ValueError): validate_template('{'+field+'}','folder')
        self.assertEqual(validate_template('{artist}/{album} [{bit_depth}bit-{sampling_rate}kHz]','folder'),
                         '{artist}/{album} [{bit_depth}bit-{sampling_rate}kHz]')
        self.assertEqual(validate_template('{artist} - {{edition}} - {title}','file'),'{artist} - {{edition}} - {title}')

    def test_migration_changes_only_exact_old_builtin_presets(self):
        for key, templates in [('folder_format',['{albumartist} — {title} ({year})','{albumartist} — {title}']),
                               ('track_format',['{artist} — {title}','{tracknumber} — {title}','{tracknumber} {artist} — {title}'])]:
            for template in templates:
                self.assertEqual(migrate_preset(key,template),template.replace(' — ',' - '))
        for value in ['Archive/{albumartist} — {title}', '{artist} — {title} [{bit_depth}]', '{artist} – {title}', '{artist} - {title}', 1, None]:
            self.assertEqual(migrate_preset('folder_format',value),value)
            self.assertEqual(migrate_preset('track_format',value),value)

    def test_qobuz_folder_and_file_quality_fields_are_supported(self):
        track=metadata();album=track.album
        folder=album.format_folder_path(config_api.ui_to_native('{artist} - {album} [{bit_depth}bit-{sampling_rate}kHz]','folder'))
        filename=track.format_track_path(config_api.ui_to_native('{track:02d} - {title} - {album} ({year}) [{bit_depth}bit-{sampling_rate}kHz]','file'))
        self.assertIn(str(album.info.bit_depth)+'bit-',folder)
        self.assertIn(str(track.info.bit_depth)+'bit-',filename)
        self.assertIn('48kHz',filename)
        self.assertIn(track.album.album,filename)
        self.assertTrue(filename.startswith('01 - '))

    def test_missing_quality_is_unknown_instead_of_fabricated(self):
        track=metadata();track.info.bit_depth=None;track.info.sampling_rate=None
        self.assertEqual(track.format_track_path('{bit_depth}/{sampling_rate}'),'Unknown/Unknown')
        track.album.info.bit_depth=None;track.album.info.sampling_rate=None
        self.assertEqual(track.album.format_folder_path('{bit_depth}/{sampling_rate}'),'Unknown/Unknown')

    def test_apple_default_and_quality_templates_use_halfwidth_hyphens(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            attrs={'name':'Song','albumName':'Album','artistName':'Artist','albumArtistName':'Album Artist','releaseDate':'2026-01-01','trackNumber':1}
            actual={'bit_depth':24,'sample_rate':96000,'codec':'alac'}
            path=output_path(root,attrs,{},'.m4a',actual)
            self.assertEqual(path.relative_to(root).as_posix(),'Album Artist - Album (2026)/Artist - Song.m4a')
            path=output_path(root,attrs,{'folder_format':'{albumartist} - {title} [{bit_depth}bit-{sampling_rate}kHz]'},'.m4a',actual)
            self.assertEqual(path.parent.name,'Album Artist - Album [24bit-96kHz]')

    def test_custom_unicode_separators_and_metadata_titles_are_not_rewritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);attrs={'name':'Song — Mix','albumName':'Album — Edition','artistName':'Artist','releaseDate':'2026-01-01'}
            path=output_path(root,attrs,{'folder_format':'{artist} — {title}','track_format':'{artist} — {title}'},'.m4a')
            self.assertIn('Album — Edition',path.parent.name)
            self.assertEqual(path.name,'Artist — Song — Mix.m4a')


class NamingPersistenceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/'settings.toml';self.cfg=Config.defaults()
        self.patches=[patch.object(config_api,'get_config',return_value=self.cfg),
                      patch.object(auth,'_QRIP_SETTINGS_PATH',str(self.path))]
        for p in self.patches:p.start();self.addCleanup(p.stop)
        self.saved=dict(auth._apple_settings)
        self.addCleanup(lambda:(auth._apple_settings.clear(),auth._apple_settings.update(self.saved)))

    async def test_save_folder_and_file_templates_independently_and_reload(self):
        folder='{artist}/{album} [{bit_depth}bit-{sampling_rate}kHz]'
        filename='{track:02d} - {artist} - {title}'
        await config_api.update_config(config_api.UpdateConfigRequest(key='folder_format',value=folder))
        await config_api.update_config(config_api.UpdateConfigRequest(key='track_format',value=filename))
        loaded=Config.defaults();auth._load_settings(loaded)
        self.assertEqual(config_api.native_to_ui(loaded.session.filepaths.folder_format,'folder'),folder)
        self.assertEqual(config_api.native_to_ui(loaded.session.filepaths.track_format,'file'),filename)
        self.assertNotIn('—',self.path.read_text(encoding='utf-8'))

    async def test_invalid_save_does_not_replace_saved_config_or_file(self):
        await config_api.update_config(config_api.UpdateConfigRequest(key='folder_format',value='{artist} - {album}'))
        before=self.path.read_bytes();old=self.cfg.session.filepaths.folder_format
        app=FastAPI();app.include_router(config_api.router,prefix='/config')
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
            for value in ['{album.__class__}','../{album}','{unsupported}',123]:
                response=await client.post('/config/update',json={'key':'folder_format','value':value})
                self.assertEqual(response.status_code,422)
                self.assertEqual(response.json()['detail']['code'],'invalid_template')
        self.assertEqual(self.cfg.session.filepaths.folder_format,old)
        self.assertEqual(self.path.read_bytes(),before)

    async def test_saved_legacy_presets_migrate_in_memory_without_unrequested_disk_write(self):
        # TOML is UTF-8 even when Windows defaults to a legacy text encoding.
        self.path.write_text('[junhao]\nfolder_format = "{albumartist} — {title} ({year})"\ntrack_format = "{artist} — {title}"\n',encoding='utf-8')
        before=self.path.read_bytes();auth._load_settings(self.cfg)
        self.assertEqual(self.cfg.session.filepaths.folder_format,'{albumartist} - {title} ({year})')
        self.assertEqual(self.cfg.session.filepaths.track_format,'{artist} - {title}')
        self.assertEqual(self.path.read_bytes(),before)
        auth._save_settings(self.cfg)
        self.assertNotIn('—',self.path.read_text(encoding='utf-8'))

    async def test_migrate_only_the_old_private_default_not_future_custom_choices(self):
        from streamrip.metadata.edition import FOLDER_FORMAT
        old = '{albumartist}/{year} - {title}{barcode}{release_type}{quality}{explicit}'
        for template in (old, 'Archive/' + old):
            self.path.write_text('[junhao]\nfolder_format = ' + json.dumps(template) + '\n', encoding='utf-8')
            before = self.path.read_bytes()
            auth._load_settings(self.cfg)
            self.assertEqual(self.cfg.session.filepaths.folder_format,
                             FOLDER_FORMAT if template == old else template)
            self.assertEqual(self.path.read_bytes(), before)
        # The user can deliberately put the former order back after upgrading.
        self.cfg.session.filepaths.folder_format = old
        auth._save_settings(self.cfg)
        reloaded = Config.defaults()
        auth._load_settings(reloaded)
        self.assertEqual(reloaded.session.filepaths.folder_format, old)

    async def test_saved_custom_unicode_template_is_preserved(self):
        folder='Archive/{albumartist} — {title} [{bit_depth}]'
        self.path.write_text('[junhao]\nfolder_format = '+json.dumps(folder)+'\n',encoding='utf-8')
        auth._load_settings(self.cfg)
        self.assertEqual(self.cfg.session.filepaths.folder_format,folder)

    async def test_new_profile_defaults_use_halfwidth_separator(self):
        with patch.object(auth,'_config',None), patch.object(auth,'_QRIP_CONFIG_PATH',str(Path(self.tmp.name)/'missing.toml')):
            cfg=auth.get_config()
        self.assertEqual(cfg.session.filepaths.folder_format,'{albumartist}/{year} - {title}{explicit}{release_type}{barcode}{quality}')
        self.assertEqual(cfg.session.filepaths.track_format,'{discnumber:02d}-{tracknumber:02d} {title}')
