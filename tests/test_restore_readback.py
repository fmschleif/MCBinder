import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
from test_direct import client,fixture
from disk_image import write_image,blank_payload
from mcbinder import main
from joymc_read import BatchWriteError

class RestoreReadbackTests(unittest.TestCase):
    def test_wire_command_counts_with_and_without_host_readback(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/'disk.atr'
            for enabled in (False,True):
                fixture(path);disk,wire=client(path,True)
                write_image(disk,1,'sd',blank_payload('sd'),readback=enabled)
                writes=[c for c in wire.commands if c[1]==0x57]
                reads=[c for c in wire.commands if c[1]==0x52]
                self.assertEqual(len(writes),720)
                self.assertEqual(len(reads),1440 if enabled else 0)

    def test_without_readback_failure_still_stops_without_retry(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/'disk.atr';fixture(path)
            disk,wire=client(path,True);wire.fault='lost-complete'
            with self.assertRaises(BatchWriteError):disk.write_raw_sectors(1,1,[bytes(128)]*8)
            self.assertEqual(len(wire.commands),1)
            self.assertTrue(disk.host.failed)

    def test_cli_restore_defaults_to_no_readback_and_flag_enables_it(self):
        with tempfile.TemporaryDirectory() as td:
            base=Path(td);image=base/'disk.atr';fixture(image)
            for flags,expected in (([],False),(['--readback'],True)):
                with patch('mcbinder.session') as session,patch('mcbinder.write_image') as write:
                    session.return_value.__enter__.return_value=object()
                    main(['restore',str(image),'--image',str(image),'--erase','D1',*flags])
                    self.assertEqual(write.call_args.kwargs['readback'],expected)
