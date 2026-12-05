# Building and testing

The direct Linux connection does not require an Atari XEX on real hardware.
All XEX sources used for emulator/reference tests are included, with no external
assembly includes. Build with ATASM 1.30:

```sh
make xex
make xex-check
```

[ATASM](https://github.com/CycoPH/atasm) can be built with `make -C src` from its
source checkout. Put `atasm` on PATH, or pass `ATASM=/path/to/atasm` to make.

| Output under build/ | Purpose |
|---|---|
| sio_probe.xex | Altirra OS/SIO mailbox test harness |
| atari_read_sector.xex | Reference reader used by 6502 regression tests |
| atari_write_sector.xex | Reference writer used by 6502 regression tests |
| atari_read_sector_rle.xex | Reference reader with RLE payload support |
| atari_write_sector_rle.xex | Reference writer with RLE payload support |

The reference reader/writer programs use the Joybridge connection, not the
Lotharek direct connection. Do not load them on a real Atari to use MCBinder.
They and the matching compatibility modules support the included regression
tests; they are not a second production connection mode.

## Automated tests

Install py65 in a virtual environment, keeping system packages visible:

```sh
python3 -m venv --system-site-packages .venv
.venv/bin/pip install -r requirements-dev.txt
make check PYTHON=.venv/bin/python
.venv/bin/python tools/test_mount.py
.venv/bin/python tools/test_mc.py
.venv/bin/python tools/test_mc_menu.py
```

FUSE tests require a normal Linux session with /dev/fuse. All these tests use
simulated disks; no USB connection is opened. Generated reports, journals,
images and Wine state are local ignored files.

## Altirra

Install Wine and obtain Altirra separately. Its built-in LLE OS is sufficient.
Use a private test instance:

```sh
make probe
python3 tools/test_altirra.py --altirra /path/to/Altirra64.exe --density sd
python3 tools/test_altirra.py --altirra /path/to/Altirra64.exe --density ed
```

Or set `ALTIRRA_EXE` and use `make test-altirra`. The included IPC helper has
source in tools/native; `make ipc` rebuilds it with MinGW-w64. Altirra tests
exercise OS/SIO commands, file operations, SD/ED formatting and readback.
They do not validate FTDI timing or the firmware/mechanics of a physical 1050.

## Hardware coverage

SD status, sector reads, DOS metadata initialization without full formatting,
a small create/readback/rename/delete operation and a read-only FUSE mount have
been verified on a real 1050 with a recent Lotharek adapter. ED and full
formatting have emulator coverage, not physical hardware verification.
Older adapters with inverted RTS require separate testing.
See [hardware procedure](HARDWARETEST.md). The default hardware session is
read-only; --write and explicit destructive targets enable writes deliberately.
