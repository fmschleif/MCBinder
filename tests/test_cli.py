import contextlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from mcbinder import main
from test_direct import fixture


class CliTests(unittest.TestCase):
    def test_no_execute_never_opens_usb(self):
        with patch('mcbinder.session',side_effect=AssertionError('USB opened')),contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(['status']),0)

    def test_destructive_target_required(self):
        with patch('mcbinder.session',side_effect=AssertionError('Disk opened')),contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):main(['format','--density','sd','--image','unused.atr'])

    def test_image_backup_and_verify(self):
        with tempfile.TemporaryDirectory() as td,contextlib.redirect_stdout(io.StringIO()):
            path=Path(td)/'source.atr';out=Path(td)/'backup.atr';fixture(path)
            self.assertEqual(main(['backup',str(out),'--image',str(path),'--density','sd','--log',str(Path(td)/'backup.jsonl')]),0)
            self.assertEqual(path.read_bytes(),out.read_bytes())
            self.assertEqual(main(['verify',str(out),'--image',str(path),'--log',str(Path(td)/'verify.jsonl')]),0)
            with patch('mcbinder.session',side_effect=AssertionError('Disk opened')):
                with self.assertRaisesRegex(ValueError,'exists'):main(['backup',str(out),'--image',str(path),'--density','sd'])
