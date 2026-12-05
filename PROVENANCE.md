# License and public sources

MCBinder is distributed under **GPL-3.0-only**, except components retaining
other compatible licenses. See [LICENSE](LICENSE). It is an independent project,
not an official Atari or Lotharek product. Project code, assembler sources,
IPC helper and tests are included in this repository; no private repository
is required to build or run it.

Public sources and third-party components:

- [Atari1029PD](https://github.com/fmschleif/Atari1029PD): adapter discovery and
  serial transport were adapted from this project, GPL-2.0-or-later, used here
  under GPL version 3.
- [AtariSIO](https://github.com/HiassofT/AtariSIO): the mode-switch source
  `tools/lotharek-switch.c` derives from Matthias Reichl's code,
  Copyright 2018–2019, GPL-2.0-or-later. Original notices and a reference copy
  are retained under `reference/atarisio/`.
- [libftdi](https://www.intra2net.com/en/developer/libftdi/): the bundled header
  retains its upstream LGPL notices. Copyright and license files are in
  `vendor/libftdi/`; runtime libftdi/libusb libraries come from the operating
  system.
- [fusepy](https://github.com/fusepy/fusepy), version 3.0.1: ISC-licensed binding
  in `vendor/fuse.py`, including its copyright and permission notice. The source
  archive is also included.

Altirra, Atari OS ROMs and Wine are not bundled. Emulator tests use Altirra's
built-in LLE OS. Test logs and journals may contain disk/file contents and are
excluded from the published sources.
