#!/usr/bin/env python3
"""The pull closeout runs under the broker-issued session, never a direct assume."""
import pathlib
import sys
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "infra/ops-control"))

import bakata_ops_closeout as closeout  # noqa: E402

BROKER_SESSION = ("arn:aws:sts::765761474007:assumed-role/"
                  "BakataControlProductionCloseout/bco-closeout-pull")
OPERATOR_SESSION = ("arn:aws:sts::765761474007:assumed-role/"
                    "AWSReservedSSO_CodexAdmin_417a2623f73c16e0/adrianCodex")


def session_with(arn=None, error=None):
    session = mock.Mock()
    sts = mock.Mock()
    if error is not None:
        sts.get_caller_identity.side_effect = error
    else:
        sts.get_caller_identity.return_value = {"Arn": arn}
    session.client.side_effect = lambda name: sts if name == "sts" else mock.Mock()
    return session, sts


class CloseoutSessionTests(unittest.TestCase):
    def test_uses_the_broker_issued_closeout_session_without_assuming(self):
        session, sts = session_with(BROKER_SESSION)
        with mock.patch.object(closeout, "_boto3_session", return_value=session):
            closeout.closeout_session()
        sts.assume_role.assert_not_called()
        self.assertEqual(session.client.call_args_list,
                         [mock.call("sts"), mock.call("s3")])

    def test_refuses_to_assume_the_role_from_an_operator_session(self):
        session, sts = session_with(OPERATOR_SESSION)
        with mock.patch.object(closeout, "_boto3_session", return_value=session):
            with self.assertRaisesRegex(closeout.Blocked,
                                        "closeout-session-unavailable"):
                closeout.closeout_session()
        sts.assume_role.assert_not_called()
        session.client.assert_called_once_with("sts")

    def test_missing_identity_fails_closed(self):
        session, _ = session_with(error=RuntimeError("denied"))
        with mock.patch.object(closeout, "_boto3_session", return_value=session):
            with self.assertRaisesRegex(closeout.Blocked,
                                        "closeout-session-unavailable"):
                closeout.closeout_session()


if __name__ == "__main__":
    unittest.main()
