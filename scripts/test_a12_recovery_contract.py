import datetime as dt
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

import a12_window_run as run

ACTIVE = 'ssm active=active enabled=enabled cred_present=yes'
SHA = 'sha /root/.aws/credentials: OK'
UNITS = tuple('bakata-host-agent-' + suffix for suffix in (
    'signal@sandbox.path', 'poller@sandbox.service', 'executor@sandbox.service',
    'stage@sandbox.service', 'install@sandbox.service', 'sts-broker.socket',
    'sts-broker.service'))
INACTIVE = [f'{unit}=inactive' for unit in UNITS]


class RecoveryContract(unittest.TestCase):
    def fixture(self, restore=(ACTIVE + '\n' + SHA,), states=INACTIVE, latency=0):
        directory = self.enter_temp()
        clock = dt.datetime(2026, 12, 19, 21, 0, 0, 250000, tzinfo=dt.timezone.utc)
        env = Mock(evidence=Path(directory))
        env.now.side_effect = lambda: clock

        def advance(seconds):
            nonlocal clock
            clock += dt.timedelta(seconds=seconds)

        env.sleep.side_effect = advance
        attempts = []

        def host(script):
            if script != run.RESTORE:
                self.assertEqual(script, run.STOP % {'units': ' '.join(UNITS)})
                return '\n'.join(states)
            attempts.append(clock)
            advance(latency)
            result = restore[min(len(attempts) - 1, len(restore) - 1)]
            if isinstance(result, Exception):
                raise result
            return result

        env.host.side_effect = host
        return run.Window(env), attempts

    def enter_temp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        return directory.name

    def setUp(self):
        out = redirect_stdout(io.StringIO())
        out.__enter__()
        self.addCleanup(out.__exit__, None, None, None)

    def test_restore_survives_actual_log_open_failure(self):
        window, attempts = self.fixture()
        window.log.mkdir()
        with self.assertRaises(OSError):
            window.close_and_restore()
        self.assertEqual(len(attempts), 1)
        self.assertEqual(list(window.log.iterdir()), [])

    def test_stop_rejects_unexpected_unit_report(self):
        for states in ([], INACTIVE[:-1], INACTIVE[:-1] + [INACTIVE[0]],
                       INACTIVE[:-1] + [UNITS[-1] + '=deactivating'],
                       INACTIVE + ['bakata-host-agent-other.service=inactive']):
            with self.subTest(states=states):
                window, attempts = self.fixture(states=states)
                window.close_and_restore()
                self.assertEqual(len(attempts), 1)
                self.assertNotIn('T_CLOSE', window.marks)
                with self.assertRaisesRegex(run.Stop, '^close-or-restore-unverified$') as caught:
                    window.collect_a12(Mock())
                self.assertEqual(caught.exception.exit_code, 2)


    def test_positive_hash_is_required(self):
        for text in (ACTIVE, ACTIVE + '\nsha /root/.aws/credentials: FAILED',
                     ACTIVE + '\n' + SHA + ' (unverified)', ACTIVE + '\n' + SHA + '\ncred-conflict'):
            with self.subTest(text=text):
                window, attempts = self.fixture(restore=(text,))
                window.close_and_restore()
                self.assertNotIn('T_RESTORE', window.marks)
                with self.assertRaisesRegex(run.Stop, '^close-or-restore-unverified$') as caught:
                    window.collect_a12(Mock())
                self.assertEqual(caught.exception.exit_code, 2)
                # A healthy SSM that cannot re-prove the checksum stops at
                # once: the agent may have rotated the file, and another
                # mutating restore cannot prove more.
                self.assertEqual(len(attempts), 1)
                self.assertIn('RESTORE_UNVERIFIED', window.marks)


    def test_held_conflict_with_healthy_agent_is_unverified_and_not_retried(self):
        window, attempts = self.fixture(restore=(ACTIVE + '\ncred-conflict\n' + SHA,))
        window.close_and_restore()
        self.assertEqual(len(attempts), 1)
        self.assertIn('RESTORE_UNVERIFIED', window.marks)
        self.assertNotIn('T_RESTORE', window.marks)

    def test_dwell_and_collector_receive_distinct_times(self):
        window, attempts = self.fixture(restore=(run.Stop('temporary'), SHA + '\n' + ACTIVE),
                                        latency=75, states=INACTIVE[::-1])
        for mark in ('T_OPEN', 'T_STOP', 'T_MASK'):
            window.mark(mark)
        window.close_and_restore()
        healthy = attempts[-1] + dt.timedelta(seconds=75)
        sampler = Mock()
        window.env.local_result.return_value = Mock(returncode=0, stdout=json.dumps(
            {'LatestDeliveryTime': (healthy + dt.timedelta(hours=1)).isoformat()}).encode())
        with patch.object(run.a12, 'build_instrument', return_value={}) as instrument, \
             patch.object(run.a12, 'run_collector', return_value=(0, {'verdict': 'PASS'})):
            sampler.finish.return_value = {}
            window.collect_a12(sampler)
        sampler.set_count.assert_called_once_with(healthy + dt.timedelta(seconds=window.post_seconds))
        self.assertEqual(instrument.call_args.kwargs['t_restore'], attempts[0])
        self.assertEqual(sampler.finish.call_args.kwargs['boundaries'][-1], attempts[0])
        self.assertEqual(window.marks['T_RESTORE_VERIFIED'], healthy.isoformat())

    def test_restore_exhausted_diagnostics_match_prior_contract(self):
        message = 'host-command-failed rc=255 connection timed out'
        window, attempts = self.fixture(restore=(run.Stop(message),))
        window.close_and_restore()
        self.assertEqual(len(attempts), 3)
        rows = [json.loads(row) for row in window.log.read_text().splitlines()]
        self.assertEqual([row['value'] for row in rows if row['mark'] in
                          ('RESTORE_RETRY', 'RESTORE_FAILED')],
                         [message] * 3 + ['manual intervention required'])


if __name__ == '__main__':
    unittest.main()
