"""Local scheduler contract; this does not install systemd units or contact WordPress."""

import configparser
import shutil
import shlex
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import ClassVar

ROOT = Path(__file__).resolve().parents[1] / 'infra' / 'prod4gb'
MEDIA = 'bakata-bcc-media'
ENTRY = '/var/www/html/wp-content/plugins/bakata-core/bin/bcc-media.php'


def unit(name):
    parser = configparser.ConfigParser(interpolation=None)
    with (ROOT / name).open(encoding='utf-8') as stream:
        parser.read_file(stream)
    return parser


class MediaUnits(unittest.TestCase):
    php: ClassVar[str | None] = shutil.which('php')

    def command(self):
        return shlex.split(unit(f'{MEDIA}.service')['Service']['ExecStart'])

    def test_own_process_and_lock(self):
        self.assertEqual(self.command()[:-1], [
            ':/usr/bin/flock', '-n', '-E', '75', '/run/lock/bakata-bcc-media.lock',
            '/usr/bin/docker', 'exec', '-u', 'www-data', 'bakata-cutover-wp',
            'php', '-d', 'display_errors=0', '-r',
        ])
        service = unit(f'{MEDIA}.service')['Service']
        self.assertEqual(service['Type'], 'oneshot')
        self.assertEqual(service['SuccessExitStatus'], '75')
        self.assertEqual(service['UMask'], '0077')
        self.assertNotIn('wp-cron.php', unit('bakata-wp-cron.service')['Service']['ExecStart'].replace('require "/var/www/html/wp-cron.php";', ''))
        self.assertIn('/run/lock/bakata-wp-cron.lock', unit('bakata-wp-cron.service')['Service']['ExecStart'])

    def test_minute_schedule_targets_only_media(self):
        timer = unit(f'{MEDIA}.timer')
        self.assertEqual(timer['Timer']['Unit'], f'{MEDIA}.service')
        self.assertEqual(timer['Timer']['OnCalendar'], '*-*-* *:*:00')
        self.assertEqual(timer['Install']['WantedBy'], 'timers.target')

    @unittest.skipUnless(php, 'PHP CLI is required for the entry point contract')
    def test_missing_entry_does_nothing_and_present_entry_runs(self):
        body = self.command()[-1]
        with tempfile.TemporaryDirectory() as temp:
            body = body.replace(ENTRY, (Path(temp) / 'entry.php').as_posix()).replace('sys_get_temp_dir()', repr(temp))
            cmd = [self.php, '-d', 'display_errors=0', '-r', body]

            def run():
                result = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=10)
                return result.returncode, result.stdout, result.stderr

            self.assertEqual(run(), (0, '', ''))
            (Path(temp) / 'entry.php').write_text('<?php echo "media entry\n"; exit(17);', encoding='utf-8')
            self.assertEqual(run(), (17, 'media entry\n', ''))

    @unittest.skipUnless(php, 'PHP CLI is required for the lock contract')
    def test_lock_setup_failure_is_an_error_not_contention(self):
        with tempfile.TemporaryDirectory() as temp:
            body = self.command()[-1]
            unopenable = body.replace('sys_get_temp_dir()', repr((Path(temp) / 'absent').as_posix()))
            unlockable = body.replace('sys_get_temp_dir() . "/bakata-bcc-media.lock"', '"php://memory"')
            for broken in (unopenable, unlockable):
                result = subprocess.run([self.php, '-d', 'display_errors=0', '-r', broken],
                                        capture_output=True, text=True, check=False, timeout=10)
                self.assertEqual((result.returncode, result.stdout, result.stderr), (1, '', 'media-lock-failed\n'))

    @unittest.skipUnless(php, 'PHP CLI is required for the lock contract')
    def test_container_lock_outlives_host_client(self):
        with tempfile.TemporaryDirectory() as temp:
            entry = Path(temp) / 'entry.php'
            entry.write_text('<?php echo "started\n"; flush(); sleep(30);', encoding='utf-8')
            body = self.command()[-1].replace(ENTRY, entry.as_posix()).replace('sys_get_temp_dir()', repr(temp))
            cmd = [self.php, '-d', 'display_errors=0', '-r', body]
            env = dict(os.environ, TMPDIR=temp)
            first = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                self.assertEqual(first.stdout.readline(), 'started\n')
                second = subprocess.run(cmd, env=env, capture_output=True, text=True, check=False, timeout=10)
                self.assertEqual((second.returncode, second.stdout, second.stderr), (75, '', ''))
            finally:
                first.kill()
                first.wait(timeout=10)


if __name__ == '__main__':
    unittest.main()
