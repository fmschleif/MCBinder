#!/usr/bin/python3
"""Install an isolated MCBinder block into the user's existing MC F2 menu."""
import argparse
import json
from pathlib import Path
import os
import re
import shlex
import stat
import sys
import time
ROOT=Path(__file__).resolve().parents[1]
START='# BEGIN MCBinder actions'
END='# END MCBinder actions'
ACTIONS=[('M','open','Laufwerk mounten'),('Q','close','Laufwerk aushaengen'),('A','backup','Diskette als ATR sichern'),('V','verify','ATR mit Diskette vergleichen'),('W','restore','ATR auf Diskette schreiben'),('F','format','Diskette formatieren (Quick/Voll)'),('I','status','Laufwerksstatus'),('C','cancel','Aktive Dateikopie abbrechen')]


def without_block(original):
    if START not in original and END not in original:return original
    if original.count(START)!=1 or original.count(END)!=1:raise ValueError('Invalid existing MCBinder menu markers')
    start,end=original.index(START),original.index(END)+len(END)
    if start>end:raise ValueError('Invalid existing MCBinder menu order')
    return original[:start]+original[end:].lstrip('\n')


def render(original,project,config,mountpoint):
    base=without_block(original)
    used=set(re.findall(r'^([^\s#=+])\s+',base,re.M));keys={};block=START+'\n'
    command=(shlex.quote(sys.executable)+' '+shlex.quote(str(project/'tools/mc_actions.py'))).replace('%','%%')
    options=(' --config='+shlex.quote(str(config))).replace('%','%%')+' --panel=%d --file=%f'
    for preferred,action,title in ACTIONS:
        key=next((x for x in preferred+'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz' if x not in used),None)
        if key is None:raise ValueError('No free MC menu hotkey')
        keys[action]=key;used.add(key);block+=f'{key}  MCBinder: {title}\n'
        block+=f'    {command} {action}{options}'+(' || exit $?' if action=='open' else '')+'\n'
        if action=='open':block+='    if [ "${MCBINDER_MC_NAV_PID:-}" = "$PPID" ]; then kill -USR1 "$PPID"; fi\n'
        block+='\n'
    return base.rstrip()+'\n\n'+block+END+'\n',keys


def install_file(path,data,private=False):
    path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    mode=stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o644
    if path.exists():
        backup=path.with_name(path.name+f'.before-mcbinder-{time.time_ns()}')
        backup.write_bytes(path.read_bytes());backup.chmod(0o600)
    temporary=path.with_name(path.name+f'.tmp-{os.getpid()}')
    with temporary.open('x') as stream:stream.write(data)
    temporary.chmod(0o600 if private else mode);temporary.replace(path)


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--bashrc',type=Path,default=Path.home()/'.bashrc');p.add_argument('--install',action='store_true');p.add_argument('--remove',action='store_true')
    p.add_argument('--menu',type=Path,default=Path.home()/'.config/mc/menu')
    p.add_argument('--config',type=Path,default=Path.home()/'.config/mcbinder/mc.json')
    p.add_argument('--mountpoint',type=Path,default=Path.home()/'.local/share/mcbinder/mnt')
    p.add_argument('--drive',type=int,choices=range(1,9),default=1);p.add_argument('--serial');p.add_argument('--image',type=Path)
    a=p.parse_args(argv);point=a.mountpoint.expanduser().absolute()
    if any(c in str(point) for c in '\n\r'):p.error('Invalid mountpoint')
    original=a.menu.read_text() if a.menu.exists() else ''
    if not original and Path('/etc/mc/mc.menu').exists():original=Path('/etc/mc/mc.menu').read_text()
    if a.remove:
        updated=without_block(original)
        if a.install:
            install_file(a.menu,updated)
            bashrc=a.bashrc.expanduser()
            if bashrc.exists():
                content=bashrc.read_text();begin='# BEGIN MCBinder navigation';end='# END MCBinder navigation'
                if begin in content and end in content:
                    first=content.index(begin);last=content.index(end,first)+len(end)
                    install_file(bashrc,content[:first]+content[last:])
        print('MCBinder menu block '+('removed' if a.install else 'removal planned')+'; other entries retained.');return 0
    updated,keys=render(original,ROOT,a.config.expanduser().absolute(),point)
    config=dict(version=1,mountpoint=str(point),drive=a.drive,serial=a.serial,image=str(a.image.expanduser().resolve()) if a.image else None)
    print('Menu: '+str(a.menu)+'\nMountpoint: '+str(point)+'\nKeys: '+json.dumps(keys))
    if a.install:
        install_file(a.config,json.dumps(config,indent=2)+'\n',private=True)
        install_file(a.menu,updated)
        bashrc=a.bashrc.expanduser()
        original_bash=bashrc.read_text() if bashrc.exists() else ''
        begin='# BEGIN MCBinder navigation';end='# END MCBinder navigation'
        if begin in original_bash:
            first=original_bash.index(begin);last=original_bash.index(end,first)+len(end)
            original_bash=original_bash[:first]+original_bash[last:]
        hook=shlex.quote(str(ROOT/'tools/mc_navigation.bash'))
        install_file(bashrc,original_bash.rstrip()+f'\n\n{begin}\n[ -r {hook} ] && . {hook}\n{end}\n')
        print('Restart MC once to activate automatic panel navigation.')
        print('Installed. F2 opens the menu. No mount or disk request started.')
    else:print('Plan only; add --install to write configuration and menu.')
    return 0
if __name__=='__main__':sys.exit(main())
