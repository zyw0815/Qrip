"""Read-only recovery fixtures; no live Windows account, WSL or disk is touched."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from apple_runtime_windows import ManagedWsl, WslRuntimeError
import apple_runtime_windows_app as app
import wsl_owner_recovery as recovery

OWNER='a'*64
PROOF='b'*64
SPEC={'files':{'/var/lib/qrip-wrapper/rootfs/system/bin/apple-music-worker':hashlib.sha256(b'fixture').hexdigest()},
      'profile':{'architecture':'x86_64','profile':'synthetic','context_profile':'synthetic','context_supported':True}}


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name).resolve()/'private';self.root.mkdir()
        self.calls=[];self.owner=OWNER;self.proof=PROOF
        self.wsl=ManagedWsl(self.root,name='Qrip-Apple-x64-fixture',runner=self.command,registry=lambda:(self.entries,'untouched-default'))
        self.wsl.install_directory.mkdir();self.disk=self.wsl.install_directory/'ext4.vhdx'
        with self.disk.open('wb') as f:f.write(b'vhdxfile');f.seek(1024**2-1);f.write(b'\0')
        self.entries={self.wsl.name.casefold():{'id':'{11111111-2222-3333-4444-555555555555}','version':2,'base_path':str(self.wsl.install_directory)}}
        self.spec=patch.object(recovery,'recovery_spec',return_value=SPEC);self.spec.start();self.addCleanup(self.spec.stop)
        self.original=hashlib.sha256(self.disk.read_bytes()).hexdigest()

    def command(self,args,**kwargs):
        self.calls.append((args,kwargs))
        return subprocess.CompletedProcess(args,0,stdout=json.dumps({'owner':self.owner,'proof':self.proof}).encode(),stderr=b'')

    def test_check_is_read_only_and_confirm_keeps_the_original_marker_and_disk(self):
        candidate=recovery.inspect(self.wsl,18081)
        self.assertFalse(self.wsl.record_path.exists())
        record=recovery.restore(self.wsl,candidate,18081)
        self.assertEqual(record['owner'],OWNER);self.assertTrue(record['recovered_record'])
        self.assertFalse(record['bootstrap_complete']);self.assertNotIn('image_sha256',record)
        self.assertEqual(hashlib.sha256(self.disk.read_bytes()).hexdigest(),self.original)
        self.assertEqual(len(self.calls),2)
        for args,kwargs in self.calls:
            self.assertEqual(args[-2:],['/usr/bin/python3','-'])
            self.assertNotIn('--import',args);self.assertNotIn('--unregister',args);self.assertNotIn('--shutdown',args)
            self.assertNotIn(b'write_text(',kwargs['input'])
        self.assertFalse(list(self.root.glob('.recovery-record-*')))

    def test_existing_record_is_never_readopted_or_overwritten(self):
        for content in ['foreign-record','{broken']:
            self.wsl.record_path.write_text(content)
            with self.assertRaisesRegex(WslRuntimeError,'wsl_recovery_record_present'):recovery.inspect(self.wsl,18081)
            self.assertEqual(self.wsl.record_path.read_text(),content)
        self.assertEqual(self.calls,[])

    def test_registration_mismatch_and_shared_location_stop_before_guest_access(self):
        self.entries[self.wsl.name.casefold()]['base_path']=str(self.root/'foreign')
        with self.assertRaises(WslRuntimeError):recovery.inspect(self.wsl,18081)
        self.entries[self.wsl.name.casefold()]['base_path']=str(self.wsl.install_directory)
        self.entries['foreign']={'version':2,'base_path':str(self.wsl.install_directory)}
        with self.assertRaisesRegex(WslRuntimeError,'registration_invalid'):recovery.inspect(self.wsl,18081)
        self.assertEqual(self.calls,[])

    def test_missing_truncated_bad_header_and_linked_disks_are_rejected(self):
        original=self.disk.read_bytes()
        for data in [b'',b'vhdxfile',b'badbytes'+original[8:]]:
            self.disk.write_bytes(data)
            with self.assertRaisesRegex(WslRuntimeError,'disk_unavailable'):recovery.inspect(self.wsl,18081)
        self.disk.unlink()
        with self.assertRaisesRegex(WslRuntimeError,'disk_unavailable'):recovery.inspect(self.wsl,18081)
        target=self.root/'foreign.vhdx';target.write_bytes(original);self.disk.symlink_to(target)
        with self.assertRaisesRegex(WslRuntimeError,'disk_unavailable'):recovery.inspect(self.wsl,18081)
        self.disk.unlink();os.link(target,self.disk)
        with self.assertRaisesRegex(WslRuntimeError,'disk_unavailable'):recovery.inspect(self.wsl,18081)
        self.assertEqual(self.calls,[])

    def test_changed_marker_components_or_registration_require_a_new_confirmation(self):
        candidate=recovery.inspect(self.wsl,18081)
        for key in ['owner','proof']:
            old=getattr(self,key);setattr(self,key,'c'*64)
            with self.subTest(key=key),self.assertRaisesRegex(WslRuntimeError,'changed'):recovery.restore(self.wsl,candidate,18081)
            setattr(self,key,old);self.assertFalse(self.wsl.record_path.exists())
        self.entries[self.wsl.name.casefold()]['id']='{22222222-2222-3333-4444-555555555555}'
        with self.assertRaisesRegex(WslRuntimeError,'changed'):recovery.restore(self.wsl,candidate,18081)

    def test_a_record_created_during_confirmation_wins_without_truncation(self):
        candidate=recovery.inspect(self.wsl,18081)
        original_link=os.link
        def racing_link(src,dst):
            Path(dst).write_text('another-process-record');return original_link(src,dst)
        with patch.object(recovery.os,'link',side_effect=racing_link),self.assertRaisesRegex(WslRuntimeError,'record_present'):
            recovery.restore(self.wsl,candidate,18081)
        self.assertEqual(self.wsl.record_path.read_text(),'another-process-record')

    def test_failed_atomic_publication_leaves_no_partial_record(self):
        candidate=recovery.inspect(self.wsl,18081)
        with patch.object(recovery.os,'link',side_effect=OSError('private-path')),self.assertRaisesRegex(WslRuntimeError,'record_write_failed'):
            recovery.restore(self.wsl,candidate,18081)
        self.assertFalse(self.wsl.record_path.exists());self.assertFalse(list(self.root.glob('.recovery-record-*')))

    def test_guest_errors_and_private_output_do_not_escape(self):
        for code,expected in [(81,'marker_invalid'),(82,'configuration_invalid'),(83,'components_mismatch'),(84,'guest_invalid'),(1,'guest_unavailable')]:
            self.wsl.runner=lambda args,**kw:subprocess.CompletedProcess(args,code,stdout=b'private-secret',stderr=b'private-owner')
            with self.subTest(code=code),self.assertRaisesRegex(WslRuntimeError,expected) as caught:recovery.inspect(self.wsl,18081)
            self.assertNotIn('private',str(caught.exception))
        self.owner='private-secret';self.wsl.runner=self.command
        with self.assertRaisesRegex(WslRuntimeError,'guest_invalid'):recovery.inspect(self.wsl,18081)


class RuntimeRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.runtime=app.WindowsAppleRuntime(env={'QRIP_DATA_DIR':str(Path(self.tmp.name).resolve()),'QRIP_WRAPPER_URL':'http://127.0.0.1:18081'})
        self.runtime._inspect=AsyncMock(return_value={'supported':True,'virtualization_available':True,'wsl_ready':True,'reboot_required':False})
        self.runtime._file=AsyncMock(side_effect=lambda fn,*args,**kwargs:fn(*args,**kwargs))
        self.candidate={'owner':OWNER,'proof':PROOF,'registration':'private','disk':[1,2]}

    async def test_candidate_stays_private_and_needs_fresh_explicit_confirmation(self):
        with patch.object(recovery,'inspect',return_value=self.candidate),patch.object(recovery,'restore',return_value={'phase':'owned'}) as restore,patch.object(self.runtime,'_resume_recovered',new=AsyncMock(return_value={'state':'ready'})):
            value=await self.runtime.check_existing_environment();self.assertEqual(set(value),{'recovery_id'})
            self.assertNotIn(OWNER,json.dumps(value));self.assertNotIn('private',json.dumps(value))
            with self.assertRaisesRegex(WslRuntimeError,'not_confirmed'):await self.runtime.recover_existing_environment(value['recovery_id'])
            restore.assert_not_called()
            self.assertEqual((await self.runtime.recover_existing_environment(value['recovery_id'],confirmed=True))['state'],'ready')
            with self.assertRaisesRegex(WslRuntimeError,'expired'):await self.runtime.recover_existing_environment(value['recovery_id'],confirmed=True)
            self.assertEqual(restore.call_count,1)

    async def test_same_recovery_api_is_available_for_win10_and_win11_profiles(self):
        for build, label in [(19045, 'win10_experimental'), (22631, 'win11')]:
            self.runtime._inspect.return_value = {'supported': True, 'virtualization_available': True,
                'wsl_ready': True, 'reboot_required': False, 'build': build, 'windows_support': label}
            with self.subTest(label=label), patch.object(recovery, 'inspect', return_value=self.candidate), \
                    patch.object(recovery, 'restore', return_value={'phase': 'owned'}) as restore, \
                    patch.object(self.runtime, '_resume_recovered', new=AsyncMock(return_value={'state': 'ready'})):
                checked = await self.runtime.check_existing_environment()
                value = await self.runtime.recover_existing_environment(checked['recovery_id'], confirmed=True)
                self.assertEqual(value['state'], 'ready')
                restore.assert_called_once_with(self.runtime.wsl, self.candidate, self.runtime.port)

    async def test_expired_or_wrong_candidate_and_preparation_busy_do_not_restore(self):
        self.runtime._owner_recovery=('a'*64,0,self.candidate)
        with self.assertRaisesRegex(WslRuntimeError,'expired'):await self.runtime.recover_existing_environment('a'*64,confirmed=True)
        self.runtime._owner_recovery=('a'*64,float('inf'),self.candidate)
        with self.assertRaisesRegex(WslRuntimeError,'expired'):await self.runtime.recover_existing_environment('b'*64,confirmed=True)
        async with self.runtime._lock:
            with self.assertRaisesRegex(WslRuntimeError,'busy'):await self.runtime.check_existing_environment()
        self.runtime._inspect.assert_not_awaited()

    async def test_recovered_service_start_does_not_install_or_stop_anything(self):
        record={'owner':OWNER,'phase':'owned','recovered_record':True,'bootstrap_complete':False}
        from types import SimpleNamespace
        wsl=SimpleNamespace(keep_alive=lambda:None,run=lambda *a,**kw:None,_write_record=lambda r:None)
        self.runtime.wsl=wsl;self.runtime._probe=AsyncMock(return_value=True)
        with patch.object(wsl,'run') as run,patch.object(wsl,'_write_record') as write:
            result=await self.runtime._resume_recovered(record)
            self.assertEqual(result['state'],'ready');self.assertTrue(write.call_args.args[0]['bootstrap_complete'])
            self.assertEqual(run.call_args.args,('/usr/bin/systemctl','start','qrip-wrapper.service'))
            self.assertEqual(run.call_count,1)

    async def test_runtime_routes_require_capability_and_confirmation_is_strict(self):
        import httpx,server,apple_runtime
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app),base_url='http://127.0.0.1') as client:
            with patch.object(server,'_API_TOKEN','synthetic-capability'),patch.object(apple_runtime.platform,'system',return_value='Windows'),patch.object(apple_runtime,'get_runtime',return_value=self.runtime),patch.object(self.runtime,'check_existing_environment',new=AsyncMock(return_value={'recovery_id':'a'*64})) as check:
                self.assertEqual((await client.post('/apple/runtime/recovery/check')).status_code,401)
                check.assert_not_awaited()
                headers={'Authorization':'Bearer synthetic-capability'}
                self.assertEqual((await client.post('/apple/runtime/recovery/check',headers=headers)).status_code,200)
                self.assertEqual((await client.post('/apple/runtime/recovery/confirm',headers=headers,json={'recovery_id':'a'*64,'confirmed':'true'})).status_code,422)


class GuestInspectionTests(unittest.TestCase):
    """Execute the real read-only checker on a synthetic filesystem, not WSL."""
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name).resolve()
        self.uid=getattr(os,'getuid',lambda:0)()
        self.files={'/opt/qrip-wrapper/wrapperd':b'fixture-daemon','/opt/qrip-wrapper/worker-launch':b'fixture-launcher',
            '/var/lib/qrip-wrapper/rootfs/system/bin/apple-music-worker':b'fixture-worker'}
        self.spec={'files':{p:hashlib.sha256(v).hexdigest() for p,v in self.files.items()},'profile':SPEC['profile']}
        for name,data in self.files.items():self.put(name,data)
        self.put('/etc/qrip-managed-owner',OWNER)
        self.put('/usr/lib/os-release','ID=ubuntu\nVERSION_ID="24.04"\n')
        self.put('/etc/wsl.conf','[boot]\nsystemd=true\n[automount]\nenabled=false\n[interop]\nenabled=false\nappendWindowsPath=false\n')
        self.unit=f'''# Qrip managed runtime {OWNER}
[Unit]
Description=Qrip Apple Music runtime
After=network-online.target
[Service]
Type=simple
User=qrip
Group=qrip
UMask=0077
WorkingDirectory=/var/lib/qrip-wrapper
Environment=WRAPPER_HOST=127.0.0.1
Environment=WRAPPER_PORT=18081
Environment=WRAPPER_ARCH=x86_64
Environment=WRAPPER_LAUNCHER=/opt/qrip-wrapper/worker-launch
Environment=WRAPPER_ROOTFS=/var/lib/qrip-wrapper/rootfs
Environment=WRAPPER_DNS=192.0.2.1
ExecStart=/opt/qrip-wrapper/wrapperd
StandardOutput=null
StandardError=journal
Environment=RUST_LOG=warn
Restart=on-failure
KillMode=control-group
[Install]
WantedBy=multi-user.target
'''
        self.put('/etc/systemd/system/qrip-wrapper.service',self.unit)
        self.put('/var/lib/qrip-wrapper/rootfs/worker-profile.json',json.dumps(self.spec['profile']))
        self.put('/var/lib/qrip-wrapper/rootfs/data/account.keep','private-synthetic-account')

    def put(self,name,value):
        p=self.root/name.lstrip('/');p.parent.mkdir(parents=True,exist_ok=True)
        p.write_bytes(value.encode() if isinstance(value,str) else value);p.chmod(0o644)

    def run_check(self,**kwargs):
        source=recovery.guest_script(self.spec,kwargs.get('port',18081)).decode()
        # The production checker always uses Linux /, root uid, pwd and x86_64.
        # Fixtures substitute only platform scaffolding, not validation logic.
        source=source.replace('ROOT = Path(\'/\')','ROOT = Path('+repr(str(self.root))+')').replace('ROOT_UID = 0','ROOT_UID = '+str(self.uid))
        source=source.replace('platform, pwd, re','platform, re')
        source=source.replace("pwd.getpwnam('qrip')",f"type('FixtureUser', (), {{'pw_uid': {self.uid}, 'pw_dir': '/var/lib/qrip-wrapper', 'pw_shell': '/usr/sbin/nologin'}})()")
        source=source.replace("if platform.machine() != 'x86_64':", "if '"+kwargs.get('architecture','x86_64')+"' != 'x86_64':")
        if os.name=='nt':source=source.replace(' or s.st_mode & 0o022','')  # NTFS stat has no Linux mode/uid model.
        return subprocess.run([sys.executable,'-'],input=source.encode(),stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=20)

    def test_complete_known_environment_is_checked_without_reading_or_changing_account_files(self):
        def inventory():return {str(p.relative_to(self.root)):hashlib.sha256(p.read_bytes()).hexdigest() for p in self.root.rglob('*') if p.is_file()}
        before=inventory();result=self.run_check();self.assertEqual(result.returncode,0,result.stderr.decode())
        value=json.loads(result.stdout);self.assertEqual(set(value),{'owner','proof'});self.assertEqual(value['owner'],OWNER)
        self.assertNotIn('private',result.stdout.decode());self.assertEqual(before,inventory())
        self.put('/var/lib/qrip-wrapper/rootfs/data/account.keep','changed-private-synthetic-account')
        self.assertEqual(json.loads(self.run_check().stdout)['proof'],value['proof'])

    def test_original_and_refreshed_ca_have_distinct_proofs_and_unknown_roots_are_rejected(self):
        name = '/var/lib/qrip-wrapper/rootfs/etc/ssl/certs/ca-certificates.crt'
        choices = (b'factory', b'refreshed')
        self.spec['files'][name] = tuple(hashlib.sha256(value).hexdigest() for value in choices)
        proofs = set()
        for content in choices:
            self.put(name, content)
            result = self.run_check()
            self.assertEqual(result.returncode, 0, result.stderr.decode())
            proofs.add(json.loads(result.stdout)['proof'])
        self.assertEqual(len(proofs), 2)
        self.put(name, b'other')
        self.assertEqual(self.run_check().returncode, 83)

    def test_marker_missing_or_mismatched_unit_is_not_invented_or_fixed(self):
        (self.root/'etc/qrip-managed-owner').unlink();self.assertEqual(self.run_check().returncode,81)
        self.put('/etc/qrip-managed-owner','c'*64);self.assertEqual(self.run_check().returncode,81)
        self.assertEqual((self.root/'etc/qrip-managed-owner').read_text(),'c'*64)

    def test_different_port_extra_service_commands_or_enabled_host_mounts_are_rejected(self):
        self.assertEqual(self.run_check(port=18080).returncode,82)
        self.put('/etc/systemd/system/qrip-wrapper.service',self.unit+'ExecStartPost=/private-command\n')
        self.assertEqual(self.run_check().returncode,82)
        self.put('/etc/systemd/system/qrip-wrapper.service',self.unit)
        self.put('/etc/wsl.conf','[boot]\nsystemd=true\n[automount]\nenabled=true\n[interop]\nenabled=false\nappendWindowsPath=false\n')
        self.assertEqual(self.run_check().returncode,82)

    def test_wrong_component_or_apple_profile_is_rejected(self):
        worker='/var/lib/qrip-wrapper/rootfs/system/bin/apple-music-worker'
        self.put(worker,b'changed');self.assertEqual(self.run_check().returncode,83)
        self.put(worker,self.files[worker]);self.put('/var/lib/qrip-wrapper/rootfs/worker-profile.json','{}')
        self.assertEqual(self.run_check().returncode,83)

    def test_linked_files_and_unreviewed_service_overrides_are_rejected(self):
        marker=self.root/'etc/qrip-managed-owner';marker.unlink()
        target=self.root/'external-owner';target.write_text(OWNER);marker.symlink_to(target)
        self.assertEqual(self.run_check().returncode,81)
        marker.unlink();self.put('/etc/qrip-managed-owner',OWNER)
        self.put('/etc/systemd/system/qrip-wrapper.service.d/qrip-auth-diagnostics.conf','[Service]\nStandardError=journal\nEnvironment=RUST_LOG=warn\n')
        self.assertEqual(self.run_check().returncode,0)
        self.put('/etc/systemd/system/qrip-wrapper.service.d/foreign.conf','[Service]\nExecStart=/private-command\n')
        self.assertEqual(self.run_check().returncode,82)

    def test_unsupported_guest_architecture_and_os_version_are_rejected(self):
        self.assertEqual(self.run_check(architecture='aarch64').returncode,84)
        self.put('/usr/lib/os-release','ID=ubuntu\nVERSION_ID="22.04"\n')
        self.assertEqual(self.run_check().returncode,84)


class LockedDiskTests(unittest.TestCase):
    setUp = RecoveryTests.setUp
    command = RecoveryTests.command
    # Keep this case separate from file-header fixtures: only native Windows
    # sharing violations defer a raw header read to the mandatory guest check.
    def test_attached_disk_read_sharing_error_still_requires_successful_guest_inspection(self):
        original=Path.open
        def opened(path,*args,**kwargs):
            if path==self.disk and args and args[0]=='rb':
                error=PermissionError('sharing');error.winerror=32;raise error
            return original(path,*args,**kwargs)
        with patch.object(Path,'open',opened):
            self.assertEqual(recovery.inspect(self.wsl,18081)['owner'],OWNER)
            self.wsl.runner=lambda args,**kw:subprocess.CompletedProcess(args,1,stdout=b'',stderr=b'')
            with self.assertRaisesRegex(WslRuntimeError,'guest_unavailable'):recovery.inspect(self.wsl,18081)
