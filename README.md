# MCBinder

**English** · [Deutsch](README.de.md)

Access Atari 1050 disks directly from Linux in **Midnight Commander**:

**Laptop → USB → Lotharek 10502PC/SIO2PC-USB → Atari 1050**

MCBinder provides FUSE file access, ATR backup and comparison, image restore,
and quick/full formatting. File access is **read-only by default**.

Supported: standard 1050 drives with 720 × 128-byte sectors (SD) or
1040 × 128-byte sectors (ED), DOS 2-compatible filesystems and selected MyDOS
layouts. Unsupported layouts are rejected or restricted to read-only access.
Double density, copy-protected originals and flux/timing images are outside
this project's scope.

[Building and testing](docs/TESTING.md) · [Deutsche Installationsanleitung](README.de.md)

## Installation

```sh
git clone https://github.com/fmschleif/MCBinder.git
cd MCBinder
sudo apt install build-essential pkg-config libusb-1.0-0-dev libftdi1-2 \
  python3-serial libfuse2t64 fuse3 mc whiptail
make
./mcbinder --help
```

These package names apply to Ubuntu 24.04. Older distributions may provide
`libfuse2` instead of `libfuse2t64`. The bundled fusepy binding requires
`libfuse.so.2` and a working `fusermount` helper; FUSE 3 alone is insufficient.

Optionally run `python3 tools/install.py --install` to create a user launcher
at `~/.local/bin/mcbinder`. Keep the project directory in place afterwards.
This launcher installer does not configure services or Midnight Commander.

## Midnight Commander F2 menu

```sh
python3 tools/install_mc_menu.py --install --mountpoint /tmp/mcbinder-mnt --drive 1
```

This adds mount/unmount, ATR backup, comparison, restore, formatting, drive
status and copy cancellation. Existing menu entries are preserved. Menu labels
and dialogs are currently in German.

**Restart MC once after installation.** The installer adds a scoped Bash hook
to `~/.bashrc` so mounting opens the disk in the active left or right panel.
Automatic panel navigation requires MC's Bash subshell, for example
`SHELL=/bin/bash mc`. Without it, use `cd /tmp/mcbinder-mnt` in MC.

- **Mount:** choose D1–D8, then read-only or read/write access. Reopening the
  current drive displays its directory. To switch drives, close copies/editors
  and activate the laptop panel first so the previous mount can be released.
- **Compare/restore ATR:** place the cursor on the desired `.atr` in the active
  laptop panel, then select the F2 action. No path entry is needed. The file
  under the cursor is used, rather than a batch of tagged files.
- **Restore/format:** confirm the target by typing its name, such as `D1`.
- **Unmount:** close copies/editors and activate the laptop panel first.

Menu shortcut letters are assigned from those still available in your existing
menu. To remove the integration:

```sh
python3 tools/install_mc_menu.py --remove --install
```

This removes MCBinder's menu block and Bash hook. Private configuration and
backups are retained. [Detailed German menu guide](docs/MC_F2.md).

## Try without hardware

```sh
python3 tools/create_demo.py /tmp/mcbinder-demo.atr
./mcbinder ls --image /tmp/mcbinder-demo.atr
mkdir -p /tmp/mcbinder-mnt
./mcbinder mc /tmp/mcbinder-mnt --image /tmp/mcbinder-demo.atr
```

The `mc` command mounts the disk, opens MC and unmounts its own session when MC
exits. Add `--write` to allow file changes. In image mode, only the specified
ATR is modified. Use `mount` instead of `mc` to mount separately and open MC
in another terminal. Unmount with `fusermount -u /tmp/mcbinder-mnt`.

## Connect a drive

Connect the 1050 directly to the Lotharek adapter and power it on. Disconnect
other SIO hosts, including Atari computers and FujiNet. If a printer IPP service
uses the same adapter, stop it before disk access:

```sh
sudo systemctl stop atari1029pd-ipp  # only if installed and using this adapter
./mcbinder devices
./mcbinder status --drive 1 --execute
./mcbinder ls --drive 1 --execute
mkdir -p /tmp/mcbinder-mnt
./mcbinder mc /tmp/mcbinder-mnt --drive 1 --execute
```

The adapter needs both USB access for mode switching and TTY access for SIO
transfers. An existing Atari1029PD installation can supply the same adapter
permissions and shared lock. See the [German hardware guide](docs/HARDWARETEST.md)
for access troubleshooting and a test procedure.

After a successful read test, add `--write` to copy files **onto** the disk.
Unmount before changing disks. A SIO error stops the session; reopen it
explicitly. After a write error, inspect the journal and disk. Commands are
never retried automatically.

## Whole-disk operations

Unmount file access first. Backup output files are not overwritten.

```sh
./mcbinder backup backup.atr --density sd --drive 1 --execute
./mcbinder verify backup.atr --drive 1 --execute
# The following commands overwrite the inserted disk:
./mcbinder restore backup.atr --drive 1 --erase D1 --execute
./mcbinder format --density ed --drive 1 --erase D1 --execute
```

`restore --format` physically formats before writing the image. `format --quick`
only initializes DOS metadata on an already formatted disk of matching density:

```sh
./mcbinder format --density sd --quick --drive 1 --erase D1 --execute
```

Full formatting initializes and checks the entire image. Formatting creates
an empty data disk without bootable DOS.

Restore writes the ATR sector by sector. Copying an ATR using MC's regular
file-copy command instead stores it as a file in the disk's DOS filesystem.

**Additional PC readback is off by default for ATR restore**, reducing drive
runtime and wear. The 1050's own write-with-verify command (SIO `$57`), SIO
checksums and fail-stop error handling remain active. To add immediate sector
readback and a final whole-disk comparison:

```sh
./mcbinder restore backup.atr --drive 1 --erase D1 --execute --readback
```

The F2 dialog calls this **Zusaetzlicher Ruecklesetest**, default **Nein**.
You can also compare later using `verify` or the F2 comparison action. This
option applies to ATR restore; FUSE file operations and formatting retain their
own checks.

All operations also work offline with `--image FILE.atr`. Without `--execute`
or `--image`, commands only display a plan and do not access USB. Other options
include `--serial`, `--device`, `--early-inverted-rts` and `--log`.
Drive addresses D1–D8 are supported. Backup requires an explicit SD/ED density;
a mismatch with the inserted disk is rejected.

## Development and testing

Install ATASM and the Python dependencies as described in
[Building and testing](docs/TESTING.md), then run:

```sh
make check PYTHON=/usr/bin/python3
/usr/bin/python3 tools/test_mount.py
/usr/bin/python3 tools/test_mc.py
/usr/bin/python3 tools/test_mc_menu.py
/usr/bin/python3 tools/test_altirra.py --altirra /path/to/Altirra64.exe --density sd
/usr/bin/python3 tools/test_altirra.py --altirra /path/to/Altirra64.exe --density ed
```

Assembler regression tests require ATASM and py65. Altirra tests require Wine
and Altirra; they use an isolated Wine prefix. Emulator coverage does not
establish physical USB timing or drive reliability. Hardware test coverage
and remaining limitations are documented in [TESTING.md](docs/TESTING.md).

[Architecture (German)](docs/ARCHITECTURE.md) · [License and public sources](PROVENANCE.md)
