#!/usr/bin/python3
"""MC F2 actions with an exclusive handoff from FUSE to whole-disk SIO."""
import argparse
import json
import os
from pathlib import Path
import shlex
import signal
import socket
import subprocess
import sys
import time
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from copy_control import endpoint
from mcbinder import main as cli


class Cancelled(Exception):pass


class Dialog:
    def run(self,kind,prompt,*args):
        result=subprocess.run(['whiptail','--title','MCBinder / Atari 1050',kind,prompt,'19','78',*args],stderr=subprocess.PIPE,text=True)
        if result.returncode:raise Cancelled()
        return result.stderr.strip()
    def ask(self,prompt,default=''):return self.run('--inputbox',prompt,default)
    def choose(self,prompt,choices):
        return self.run('--menu',prompt,str(len(choices)),*[part for pair in choices for part in pair])


def session_info(point):
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as sock:
        sock.settimeout(3);sock.connect(str(endpoint(point)));sock.sendall(b'info\n');data=bytearray()
        while not data.endswith(b'\n'):
            part=sock.recv(4096)
            if not part or len(data)>65536:raise RuntimeError('Invalid mount session response')
            data.extend(part)
    value=json.loads(data)
    if value.get('version')!=1 or value.get('mountpoint')!=str(point):raise RuntimeError('Mount session mismatch')
    return value


def parameters(config,info=None):
    values=dict(config)
    if info:
        options=info['options']
        if options.get('demo'):raise ValueError('Use an ATR image for offline whole-disk operations')
        for name in ('drive','image','serial','device','early_inverted_rts','write','journal_dir'):
            if name in options:values[name]=options[name]
    return values


def disk_arguments(values):
    args=['--drive',str(values['drive'])]
    if values.get('image'):args+=['--image',str(values['image'])]
    else:
        args+=['--execute']
        for key in ('serial','device'):
            if values.get(key):args+=['--'+key,str(values[key])]
        if values.get('early_inverted_rts'):args+=['--early-inverted-rts']
    return args


def remount(point,values,state):
    point.mkdir(parents=True,exist_ok=True)
    if os.path.ismount(point) or any(point.iterdir()):raise ValueError('Mountpoint is occupied')
    state.mkdir(parents=True,exist_ok=True,mode=0o700)
    args=[sys.executable,str(ROOT/'mcbinder.py'),'mount',str(point),*disk_arguments(values)]
    if values.get('write'):args+=['--write']
    if values.get('journal_dir'):args+=['--journal-dir',str(values['journal_dir'])]
    path=state/f'mount-{time.time_ns()}.log'
    with path.open('xb') as log:process=subprocess.Popen(args,cwd=ROOT,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
    try:
        until=time.monotonic()+120
        while time.monotonic()<until:
            if os.path.ismount(point):return
            if process.poll() is not None:raise RuntimeError('Mount failed; see '+str(path))
            time.sleep(.1)
        raise TimeoutError('Mount timeout; see '+str(path))
    except BaseException:
        if process.poll() is None:process.terminate();process.wait(timeout=10)
        raise


def unmount(point,info):
    if session_info(point)!=info:raise RuntimeError('Mount changed; invoke the action again')
    result=subprocess.run(['fusermount','-u',str(point)],cwd=ROOT,capture_output=True,text=True)
    if result.returncode:raise RuntimeError('Laufwerk noch belegt. Im MC zuerst das Notebook-Panel aktivieren und Kopien/Editoren schliessen. '+result.stderr.strip())
    until=time.monotonic()+10
    while endpoint(point).exists() and time.monotonic()<until:time.sleep(.05)
    if endpoint(point).exists():raise RuntimeError('Old mount has not released its session')
    # The control socket is removed just before serial.close/lock release.
    time.sleep(.2)


def local_path(value,point):
    path=Path(value).expanduser().resolve()
    if path==point or point in path.parents:raise ValueError('ATR-Dateien muessen ausserhalb des Diskettenmounts auf dem Notebook liegen')
    return path


def request_navigation(point):
    pid=os.environ.get('MCBINDER_MC_NAV_PID','')
    if not pid.isdigit():
        print('Panelwechsel: MC nach Installation der Bash-Anbindung neu starten.\nManuell: cd '+shlex.quote(str(point)))
        return
    directory=Path(os.environ.get('XDG_RUNTIME_DIR','/tmp'))/f'mcbinder-nav-{os.getuid()}'
    directory.mkdir(mode=0o700,exist_ok=True)
    if directory.is_symlink() or directory.stat().st_uid!=os.getuid() or directory.stat().st_mode & 0o077:
        raise RuntimeError('Unsafe MC navigation directory')
    path=directory/pid
    temporary=directory/f'{pid}.{os.getpid()}'
    with temporary.open('x') as stream:stream.write(str(point)+'\n')
    temporary.chmod(0o600);temporary.replace(path)


def run_action(config,action,panel,file,dialog=None,runner=cli):
    dialog=dialog or Dialog();point=Path(config['mountpoint']).expanduser().resolve()
    state=Path(os.environ.get('XDG_STATE_HOME',Path.home()/'.local/state'))/'mcbinder/mc'
    info=session_info(point) if os.path.ismount(point) else None
    values=parameters(config,info);target=f'D{values["drive"]}'
    if action=='open':
        current=int(values['drive'])
        drives=[current]+[d for d in range(1,9) if d!=current]
        selected=dialog.choose('Laufwerk auswaehlen'+(f' (aktuell D{current} eingebunden)' if info else ''),[(str(d),f'D{d}') for d in drives])
        if selected not in [str(d) for d in range(1,9)]:raise ValueError('Invalid drive')
        values['drive']=int(selected);target=f'D{selected}'
        if info and values['drive']!=current:
            unmount(point,info);info=None
        if info:
            request_navigation(point)
            print(target+' ist bereits eingebunden: '+str(point));return 0
        values['write']=dialog.choose('Zugriff auf '+target,[('ro','Nur lesen'),('rw','Lesen und Schreiben')])=='rw'
        remount(point,values,state)
        request_navigation(point)
        print(target+' eingebunden: '+str(point));return 0
    if action=='close':
        if info:unmount(point,info)
        print('MCBinder ausgehaengt.');return 0
    if action=='cancel':
        if not info:raise ValueError('Kein Mount aktiv')
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as sock:
            sock.settimeout(3);sock.connect(str(endpoint(point)));sock.sendall(b'cancel\n');print(sock.recv(1024).decode())
        return 0
    panel=local_path(panel,point)
    args=[action];source=None
    if action in ('restore','verify'):
        if not file or file=='..':
            raise ValueError('Im aktiven Notebook-Panel zuerst eine ATR-Datei mit dem Cursor auswaehlen')
        source=local_path(panel/file,point)
        if source.suffix.lower()!='.atr' or not source.is_file():
            raise ValueError('Die Datei unter dem Cursor muss eine ATR-Datei auf dem Notebook sein')
        print('Ausgewaehlte ATR: '+str(source))
        from disk_image import decode_atr
        if source.stat().st_size not in (92176,133136):raise ValueError('ATR muss ein SD- oder ED-Abbild fuer die 1050 sein')
        decode_atr(source.read_bytes())
        args.append(str(source))
    if action in ('backup','format'):
        density=dialog.choose('Dichte fuer '+target,[('sd','Single Density (720 x 128)'),('ed','Enhanced Density (1040 x 128)')])
        if density not in ('sd','ed'):raise ValueError('Invalid density')
        args+=['--density',density]
    if action=='backup':
        output=local_path(dialog.ask('ATR-Sicherungsdatei auf dem Notebook',str(panel/'diskette.atr')),point)
        if output.exists():raise ValueError('Ausgabedatei existiert bereits')
        args.insert(1,str(output))
    if action=='format':
        mode=dialog.choose('Formatierung fuer '+target,[('quick','Quick: nur DOS-Verwaltung initialisieren'),('full','Voll: physisch formatieren und ganze Diskette initialisieren')])
        if mode=='quick':args+=['--quick']
        elif mode!='full':raise ValueError('Invalid format mode')
    if action=='restore':
        mode=dialog.choose(source.name+' auf '+target,[('write','Rueckschreiben bei passender Dichte'),('format','Vorher physisch formatieren')])
        if mode=='format':args+=['--format']
        elif mode!='write':raise ValueError('Invalid restore mode')
        readback=dialog.choose('Zusaetzlicher Ruecklesetest (mehr Laufwerksbetrieb)',[('no','Nein (Standard): nur Schreibpruefung der 1050'),('yes','Ja: Sektoren ruecklesen und ganze Diskette vergleichen')])
        if readback=='yes':args+=['--readback']
        elif readback!='no':raise ValueError('Invalid readback mode')
    if action in ('restore','format'):
        description=(source.name+' -> '+target) if source else target
        if dialog.ask(f'{description}: Diskette wird veraendert. Zum Bestaetigen genau {target} eingeben')!=target:raise Cancelled()
        args+=['--erase',target]
    args+=disk_arguments(values)
    state.mkdir(parents=True,exist_ok=True,mode=0o700)
    args+=['--log',str(state/f'{action}-{time.time_ns()}.jsonl')]
    # All dialogs/input validation happen before unmounting or disk access.
    detached=False;success=False
    try:
        if info:unmount(point,info);detached=True
        result=runner(args);success=result==0;return result
    finally:
        # Do not silently resume disk access after an uncertain transmission.
        if detached and success:remount(point,values,state)
        elif detached:print('Mount bleibt nach Fehler geschlossen. Diskette und Protokoll pruefen.',file=sys.stderr)


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('action',choices=['open','close','backup','restore','verify','format','status','cancel'])
    p.add_argument('--config',type=Path,required=True);p.add_argument('--panel',default=str(Path.home()));p.add_argument('--file',default='')
    a=p.parse_args(argv)
    try:return run_action(json.loads(a.config.read_text()),a.action,a.panel,a.file)
    except Cancelled:print('Abgebrochen; keine Aktion ausgefuehrt.');return 0
    except KeyboardInterrupt:print('Abgebrochen. Bei Schreibzugriffen Diskette und Protokoll pruefen.',file=sys.stderr);return 130
    except (OSError,ValueError,RuntimeError) as exc:print('MCBinder: '+str(exc),file=sys.stderr);return 1
if __name__=='__main__':sys.exit(main())
