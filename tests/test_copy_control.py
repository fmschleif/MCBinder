import os
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import patch
from copy_control import CopyControl

class ControlRecoveryTests(unittest.TestCase):
    def test_recovers_abandoned_socket_but_refuses_second_owner(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/'control.sock'
            stale=socket.socket(socket.AF_UNIX);stale.bind(str(path));stale.close()
            with patch('copy_control.endpoint',return_value=path):
                control=CopyControl(td)
                try:
                    with self.assertRaises(BlockingIOError):CopyControl(td)
                    self.assertTrue(path.exists())
                finally:control.close()
                self.assertFalse(path.exists())

    def test_never_removes_socket_of_legacy_active_server(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/'control.sock'
            server=socket.socket(socket.AF_UNIX);server.bind(str(path));server.listen(1)
            try:
                with patch('copy_control.endpoint',return_value=path):
                    with self.assertRaisesRegex(RuntimeError,'still active'):CopyControl(td)
                self.assertTrue(path.exists())
            finally:server.close()
