import fcntl
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import desktop_network as net


class DesktopRecoveryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.calls = []
        self.probe_modes = []
        self.idle = ['', '']
        self.probes = [73, 0]

    def docker(self, *args, **kwargs):
        self.calls.append(args[0])
        stdout, code = '', 0
        if args[0] == 'context':
            stdout = 'desktop-linux unix:///local.sock\n'
        elif args[0] == 'ps':
            stdout = self.idle.pop(0)
        elif args[0] == 'run':
            self.assertIn('--read-only', args)
            self.assertNotIn('--mount', args)
            self.probe_modes.append(args[-2])
            code = self.probes.pop(0)
        return subprocess.CompletedProcess(args, code, stdout=stdout, stderr='')

    def guard(self, host_online=True):
        with patch.object(net.sys, 'platform', 'darwin'), patch.dict(net.os.environ, DOCKER_HOST='', BLACKBOX_IDLE_REPAIR='1'), \
                patch.object(net, 'LOCK', self.root / 'lock'), patch.object(net, 'recent_stall', return_value=True), \
                patch.object(net, 'host_tls_available', return_value=host_online), patch.object(net, 'docker', self.docker):
            with net.startup_guard('gateway', ['104.18.32.47']):
                pass

    def test_live_kernel_signal_and_time_window(self):
        log = self.root / 'init.log'
        log.write_text(json.dumps({'component': 'kmsg', 'time': '2026-01-01T00:00:00.125Z',
                                   'msg': 'virtio_net virtio0 eth0: NETDEV WATCHDOG: transmit queue 0 timed out'}) + '\n')
        self.assertTrue(net.recent_stall(log, 1767225605))
        self.assertFalse(net.recent_stall(log, 1767225900))
        log.write_text('HTTP 502\n')
        self.assertFalse(net.recent_stall(log, 1767225605))

    def test_idle_restart_once_then_verify_and_prevent_repeated_restart(self):
        self.guard()
        self.assertEqual(self.calls, ['context', 'ps', 'run', 'ps', 'desktop', 'run'])
        self.assertEqual(self.probe_modes, ['tcp', 'tls'])
        self.idle, self.probes = ['', ''], [73]
        with self.assertRaisesRegex(ValueError, '十分钟'):
            self.guard()
        self.assertEqual(self.calls.count('desktop'), 1)

    def test_failed_verification_stops_before_launch(self):
        self.probes = [73, 2]
        with self.assertRaisesRegex(ValueError, '本轮未提交'):
            self.guard()
        self.assertEqual(self.calls.count('desktop'), 1)

    def test_no_restart_for_workloads_including_one_starting_during_probe(self):
        for idle in (['other container'], ['', 'new container']):
            self.idle, self.probes = idle, [73]
            self.guard()
        self.assertNotIn('desktop', self.calls)

    def test_no_restart_when_host_is_offline_or_network_error_is_inconclusive(self):
        self.guard(host_online=False)
        self.idle, self.probes = [''], [2]
        self.guard()
        self.assertNotIn('desktop', self.calls)

    def test_other_launcher_in_progress_prevents_restart(self):
        with (self.root / 'lock').open('a+') as other:
            fcntl.flock(other, fcntl.LOCK_SH)
            self.guard()
        self.assertEqual(self.calls, [])
