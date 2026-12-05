"""Test-only DCB backend in an isolated Altirra instance, no USB access.

This tests OS/SIO command semantics and the filesystem. It does NOT test
FTDI framing, RTS timing or physical 1050 mechanics.
"""
from pathlib import Path
import os
import fcntl
import subprocess
import time
from ipc_client import IpcClient
ROOT=Path(__file__).resolve().parents[1]
DEFAULT_EXE=Path(os.environ.get('ALTIRRA_EXE','Altirra64.exe'))
def winpath(p):return 'Z:'+str(Path(p).resolve()).replace('/','\\')


class AltirraHost:
    def __init__(self,image,state,exe=DEFAULT_EXE):
        exe=Path(exe).expanduser().resolve()
        if not exe.is_file():raise FileNotFoundError('Set --altirra /path/to/Altirra64.exe or ALTIRRA_EXE')
        self.state=Path(state).resolve();self.state.mkdir(parents=True,exist_ok=True)
        self.state_lock=(self.state/'session.lock').open('a')
        try:fcntl.flock(self.state_lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            self.state_lock.close();raise RuntimeError('This Altirra test state is already in use')
        self.failed=False;self.number=0;self.snapshots=0;self.ipc=None;self.process=None
        self.env=dict(os.environ,WINEPREFIX=str(self.state/'wine'),WINEDLLOVERRIDES='mscoree,mshtml=',WINEDEBUG='-all')
        self.log=(self.state/'host.log').open('w')
        try:
            if not (self.state/'wine/system.reg').exists():subprocess.run(['wineboot','-u'],env=self.env,stdout=self.log,stderr=self.log,timeout=60,check=True)
            ini=self.state/'Altirra.ini'
            ini.write_text('[User\\Software\\virtualdub.org\\Altirra]\n"ShownSetupWizard" = 1\n[User\\Software\\virtualdub.org\\Altirra\\Settings]\n"Startup: Reuse program instance" = 0\n"Display: Direct3D" = 0\n[User\\Software\\virtualdub.org\\Altirra\\Profiles\\00000000]\n"Pause when inactive" = 0\n')
            args=['wine',str(exe),'/portablealt',winpath(ini),'/nosingleinstance','/autotest','/hardware:800xl','/kernel:lle','/memsize:64K','/nobasic','/pal','/bootvrw','/disk',winpath(image),'/run',winpath(ROOT/'build/sio_probe.xex')]
            self.process=subprocess.Popen(args,cwd=self.state,env=self.env,stdout=self.log,stderr=self.log)
            time.sleep(3)
            self.ipc=IpcClient(ROOT/'tools/native/altirra_ipc.exe',self.env,self.state)
            self.send(['.logopen debug.log'])
            until=time.monotonic()+40
            while time.monotonic()<until:
                memory=self.snapshot()
                if memory[6]==0xa5:break
                time.sleep(.1)
            else:raise TimeoutError('Altirra DCB harness did not start')
        except BaseException:self.close();raise

    def send(self,commands):self.ipc.send(commands,winpath(self.state))

    def snapshot(self):
        self.snapshots+=1
        target=self.state/f'mailbox-{self.snapshots}.bin';target.unlink(missing_ok=True)
        until=time.monotonic()+10
        while time.monotonic()<until:
            # Repeating this read-only debugger snapshot cannot repeat SIO.
            self.send([f'.writemem "{winpath(target)}" $600 L280'])
            for _ in range(20):
                if target.exists() and target.stat().st_size==640:return target.read_bytes()
                time.sleep(.01)
        raise TimeoutError('Altirra snapshot timed out')

    def transact(self,drive,command,sector=0,payload=b''):
        if self.failed:raise RuntimeError('Altirra session stopped after failure')
        if not 1<=drive<=8 or command not in (0x52,0x53,0x57,0x21,0x22):raise ValueError('Invalid command')
        if command==0x57 and len(payload)!=128:raise ValueError('Invalid write length')
        request=bytearray(640);request[:5]=bytes([1,command,drive,sector&255,sector>>8]);request[6]=0xa5
        request[7]=(self.number+1)%255+1
        request[8]=0
        request[512:512+len(payload)]=payload
        (self.state/'request.bin').write_bytes(request)
        self.number+=1
        try:
            self.send([f'.readmem "{winpath(self.state / 'request.bin')}" $600 L280'])
            time.sleep(.05)
            until=time.monotonic()+(180 if command in (0x21,0x22) else 35)
            while time.monotonic()<until:
                data=self.snapshot()
                if data[0]==0 and data[8]==request[7]:
                    if data[5]!=1:raise RuntimeError(f'Altirra SIO status ${data[5]:02X}')
                    return data[512:512+(4 if command==0x53 else 0 if command==0x57 else 128)]
                time.sleep(.05)
            raise TimeoutError('Altirra SIO command timeout')
        except BaseException:self.failed=True;raise

    def close(self):
        if self.ipc:self.ipc.close();self.ipc=None
        if self.process:
            subprocess.run(['wineserver','-k'],env=self.env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            try:self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:self.process.kill();self.process.wait()
        self.log.close()
        self.state_lock.close()
