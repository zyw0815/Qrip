"""Win10 experiment policy and unchanged WSL prerequisites; not a Win10 live test (#123)."""
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

from windows_system import WindowsSystem, safe_system_diagnostics


class Win10PolicyTests(unittest.TestCase):
    def inspect(self, build=19045, architecture='AMD64', **extra):
        info = {'architecture': architecture, 'build': build, 'os_product_type': 1, 'hypervisor': True, 'virtualization': True,
            'feature': 1, 'service': 'Running', 'installed_wsl_version': '3.0.5.0', 'boot': 'fixture'}
        info.update(extra)
        reply = subprocess.CompletedProcess([], 0, stdout=b'WSL version: 3.0.5.0', stderr=b'')
        with TemporaryDirectory() as directory, patch('windows_system.powershell', return_value=info), \
                patch('windows_system.subprocess.run', return_value=reply) as command:
            value = WindowsSystem(Path(directory)).inspect()
        return value, command.call_count

    def test_win10_versions_from_2004_are_experimental_and_still_check_wsl(self):
        for build in (19041, 19042, 19043, 19044, 19045, 19046, 21999):
            with self.subTest(build=build):
                value, calls = self.inspect(build)
                self.assertIs(value['supported'], True)
                self.assertEqual(value['windows_support'], 'win10_experimental')
                self.assertTrue(value['wsl_ready'])
                self.assertEqual(value['wsl_control_check'], 'completed')
                self.assertEqual(calls, 2)

    def test_win11_x64_support_is_unchanged(self):
        for build in (22000, 22631, 26100, 26200):
            value, calls = self.inspect(build)
            self.assertTrue(value['supported'])
            self.assertEqual(value['windows_support'], 'win11')
            self.assertTrue(value['wsl_ready'])
            self.assertEqual(calls, 2)

    def test_builds_below_the_fixed_wsl_floor_are_not_silently_enabled(self):
        for build in (7601, 17763, 18362, 18363, 19040):
            value, calls = self.inspect(build)
            self.assertFalse(value['supported'])
            self.assertEqual(value['windows_support'], 'unsupported')
            self.assertFalse(value['wsl_ready'])
            self.assertEqual(calls, 0)

    def test_win10_experiment_requires_a_desktop_not_a_server_or_unknown_sku(self):
        for product_type in (2, 3, 0, 4, None, True, 1.0, 'private'):
            value, calls = self.inspect(20348, os_product_type=product_type)
            self.assertFalse(value['supported'])
            self.assertEqual(value['windows_support'], 'unsupported')
            self.assertEqual(calls, 0)

    def test_product_type_is_a_bounded_numeric_diagnostic(self):
        self.assertEqual(safe_system_diagnostics({'os_product_type': 1}, {})['checks']['os_product_type'], 1)
        for value in (0, 4, True, 'private', {}):
            self.assertNotIn('os_product_type', safe_system_diagnostics({'os_product_type': value}, {})['checks'])

    def test_experiment_does_not_enable_x86_or_arm64(self):
        for architecture in ('x86', 'ARM64', 'unknown'):
            value, calls = self.inspect(architecture=architecture)
            self.assertFalse(value['supported'])
            self.assertEqual(value['windows_support'], 'unsupported')
            self.assertEqual(calls, 0)

    def test_virtualization_feature_and_service_are_still_required(self):
        for extra in ({'hypervisor': False, 'virtualization': False}, {'feature': 2}, {'service': 'Missing'}):
            value, calls = self.inspect(**extra)
            self.assertTrue(value['supported'])
            self.assertEqual(value['windows_support'], 'win10_experimental')
            self.assertFalse(value['wsl_ready'])
            self.assertEqual(calls, 0)

    def test_win10_both_commands_timing_out_is_not_ready(self):
        info = {'architecture': 'AMD64', 'build': 19045, 'os_product_type': 1, 'hypervisor': True, 'feature': 1,
            'service': 'Running', 'installed_wsl_version': '3.0.5.0', 'boot': 'fixture'}
        with TemporaryDirectory() as directory, patch('windows_system.powershell', return_value=info), \
                patch('windows_system.subprocess.run', side_effect=subprocess.TimeoutExpired('fixture', 20)) as command:
            value = WindowsSystem(Path(directory)).inspect()
        self.assertFalse(value['wsl_ready'])
        self.assertEqual(value['wsl_version_check'], 'timeout')
        self.assertEqual(value['wsl_control_check'], 'timeout')
        self.assertEqual(command.call_count, 2)

    def test_diagnostics_only_accept_fixed_compatibility_labels(self):
        for label in ('win10_experimental', 'win11', 'unsupported'):
            report = safe_system_diagnostics({'windows_support': label, 'account': 'private'}, {})
            self.assertEqual(report['checks']['windows_support'], label)
            self.assertNotIn('private', json.dumps(report))
        for label in ('private path', {}, True, None):
            self.assertNotIn('windows_support', safe_system_diagnostics({'windows_support': label}, {})['checks'])


class Win10CapabilitiesTests(unittest.IsolatedAsyncioTestCase):
    async def test_experiment_label_does_not_claim_ready_or_bypass_preparation(self):
        from apple_runtime_windows_app import WindowsAppleRuntime
        with TemporaryDirectory() as directory:
            runtime = WindowsAppleRuntime(env={'QRIP_DATA_DIR': directory})
            runtime._inspect = AsyncMock(return_value={'supported': True, 'virtualization_available': True,
                'build': 19045, 'windows_support': 'win10_experimental', 'wsl_ready': False})
            caps = await runtime.capabilities()
            self.assertEqual(caps['windows_support'], 'win10_experimental')
            self.assertTrue(caps['can_prepare'])
            self.assertFalse(caps['can_import_package'])
            self.assertFalse(caps['can_acquire_installer'])
            status = await runtime.status()
            self.assertEqual(status['windows_support'], 'win10_experimental')
            self.assertNotEqual(status['state'], 'ready')
