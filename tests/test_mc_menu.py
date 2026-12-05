import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from tools.install_mc_menu import render,without_block,START,END
from tools.mc_actions import run_action,Cancelled,local_path,request_navigation
from test_direct import fixture


class Answers:
    def __init__(self,*answers):self.answers=iter(answers)
    def ask(self,*args):return next(self.answers)
    def choose(self,*args):return next(self.answers)


class MenuTests(unittest.TestCase):
    def test_open_selects_drive_and_reuses_only_same_drive(self):
        config=dict(mountpoint='/tmp/test-mcbinder',drive=1,image='disk.atr')
        info=dict(options=dict(drive=1,image='disk.atr',write=False))
        with patch('tools.mc_actions.os.path.ismount',return_value=True),patch('tools.mc_actions.session_info',return_value=info),patch('tools.mc_actions.unmount') as detach,patch('tools.mc_actions.remount') as attach,patch('tools.mc_actions.request_navigation'):
            run_action(config,'open','/tmp','',Answers('1'))
            detach.assert_not_called();attach.assert_not_called()
            run_action(config,'open','/tmp','',Answers('8','ro'))
            detach.assert_called_once()
            self.assertEqual(attach.call_args.args[1]['drive'],8)
            self.assertFalse(attach.call_args.args[1]['write'])

    def test_selected_atr_with_spaces_is_used_without_path_prompt(self):
        with tempfile.TemporaryDirectory() as td:
            base=Path(td);image=base/'My disk.ATR';fixture(image)
            config=dict(mountpoint=str(base/'mnt'),drive=1,image='disk.atr')
            with patch('tools.mc_actions.os.path.ismount',return_value=False),patch.dict('os.environ',{'XDG_STATE_HOME':str(base/'state')}):
                calls=[]
                self.assertEqual(run_action(config,'verify',str(base),image.name,Answers(),runner=lambda args:calls.append(args) or 0),0)
                self.assertEqual(calls[0][:2],['verify',str(image)])
                for choice,expected in (('no',False),('yes',True)):
                    calls=[]
                    self.assertEqual(run_action(config,'restore',str(base),image.name,Answers('write',choice,'D1'),runner=lambda args:calls.append(args) or 0),0)
                    self.assertEqual('--readback' in calls[0],expected)
                for name in ('','..','missing.atr','text.txt'):
                    with self.assertRaises(ValueError):
                        run_action(config,'verify',str(base),name,Answers(),runner=lambda args:self.fail('IO started'))

    def test_navigation_request_is_scoped_to_subshell_and_private(self):
        with tempfile.TemporaryDirectory() as td:
            with patch.dict('os.environ',{'XDG_RUNTIME_DIR':td,'MCBINDER_MC_NAV_PID':'12345'}):
                request_navigation(Path('/tmp/mount with spaces'))
            import os
            path=Path(td)/f'mcbinder-nav-{os.getuid()}'/'12345'
            self.assertEqual(path.read_text(),'/tmp/mount with spaces\n')
            self.assertEqual(path.stat().st_mode & 0o777,0o600)

    def test_preserves_other_blocks_and_idempotent(self):
        original='M  Existing entry\n    true\n# BEGIN JoyMC ATR actions\nA Other\n    true\n# END JoyMC ATR actions\n'
        text,keys=render(original,Path('/project'),Path('/config'),Path('/mount'))
        self.assertIn(original.rstrip(),text);self.assertNotEqual(keys['open'],'M');self.assertNotEqual(keys['backup'],'A')
        self.assertEqual(len(keys),len(set(keys.values())))
        again,_=render(text,Path('/project'),Path('/config'),Path('/mount'))
        self.assertEqual(text,again);self.assertEqual(text.count(START),1)
        self.assertIn('Existing entry',without_block(text));self.assertNotIn(START,without_block(text))

    def test_cancel_before_write_never_unmounts_or_opens_disk(self):
        with tempfile.TemporaryDirectory() as td:
            base=Path(td);point=base/'mount'
            config=dict(mountpoint=str(point),drive=1,image=None)
            with patch('tools.mc_actions.os.path.ismount',return_value=False),patch('tools.mc_actions.cli',side_effect=AssertionError('disk opened')):
                with self.assertRaises(Cancelled):run_action(config,'format',str(base),'',Answers('sd','quick','wrong'),runner=lambda args:self.fail('write started'))

    def test_restore_validation_precedes_handoff(self):
        with tempfile.TemporaryDirectory() as td:
            base=Path(td);bad=base/'bad.atr';bad.write_bytes(b'wrong')
            config=dict(mountpoint=str(base/'mount'),drive=1)
            with patch('tools.mc_actions.os.path.ismount',return_value=False),patch('tools.mc_actions.unmount',side_effect=AssertionError('unmounted')):
                with self.assertRaises(ValueError):run_action(config,'restore',str(base),bad.name,Answers(str(bad)),runner=lambda args:self.fail('write started'))

    def test_failed_whole_disk_action_does_not_remount(self):
        with tempfile.TemporaryDirectory() as td:
            base=Path(td);config=dict(mountpoint=str(base/'mount'),drive=1,image='disk.atr')
            info=dict(options=dict(drive=1,image='disk.atr',write=True))
            with patch('tools.mc_actions.os.path.ismount',return_value=True),patch('tools.mc_actions.session_info',return_value=info),patch('tools.mc_actions.unmount') as detach,patch('tools.mc_actions.remount') as attach,patch.dict('os.environ',{'XDG_STATE_HOME':str(base/'state')}):
                self.assertEqual(run_action(config,'status',str(base),'',runner=lambda args:4),4)
                detach.assert_called_once();attach.assert_not_called()

    def test_successful_action_restores_original_write_mode(self):
        with tempfile.TemporaryDirectory() as td:
            base=Path(td);config=dict(mountpoint=str(base/'mount'),drive=1,image='disk.atr')
            info=dict(options=dict(drive=3,image='/other.atr',write=True))
            with patch('tools.mc_actions.os.path.ismount',return_value=True),patch('tools.mc_actions.session_info',return_value=info),patch('tools.mc_actions.unmount'),patch('tools.mc_actions.remount') as attach,patch.dict('os.environ',{'XDG_STATE_HOME':str(base/'state')}):
                self.assertEqual(run_action(config,'status',str(base),'',runner=lambda args:0),0)
                self.assertTrue(attach.call_args.args[1]['write']);self.assertEqual(attach.call_args.args[1]['drive'],3)

    def test_image_format_and_backup_through_menu(self):
        with tempfile.TemporaryDirectory() as td:
            base=Path(td);image=base/'disk.atr';fixture(image)
            config=dict(mountpoint=str(base/'mount'),drive=1,image=str(image))
            with patch.dict('os.environ',{'XDG_STATE_HOME':str(base/'state')}):
                self.assertEqual(run_action(config,'format',str(base),'',Answers('sd','quick','D1')),0)
                output=base/'saved.atr'
                self.assertEqual(run_action(config,'backup',str(base),'',Answers('sd',str(output))),0)
                self.assertEqual(output.read_bytes(),image.read_bytes())
                self.assertEqual(run_action(config,'verify',str(base),output.name,Answers()),0)
            with self.assertRaises(ValueError):local_path(base/'mount'/'inside.atr',base/'mount')
