# License and provenance

MCBinder is distributed under **GPL-3.0-only**, except components retaining
other compatible licenses. See LICENSE. It is an independent project, not an
official Atari or Lotharek product.

The DOS/FUSE filesystem, image operations, reference Atari assembler and
associated regression tests originate in the user's JoyMC `joymc_fuse_v01`
project, GPL-3.0-only. Local copies are included; no runtime imports from that
project are needed. The original project is not modified.

Adapter discovery and serial transport were adapted from Atari1029PD,
GPL-2.0-or-later, used here under GPL version 3. The mode-switch source
`tools/lotharek-switch.c` derives from AtariSIO by Matthias Reichl,
Copyright 2018–2019, GPL-2.0-or-later; its original notices are retained.
See https://github.com/HiassofT/AtariSIO and reference/atarisio/COPYING.

The libftdi header retains its upstream LGPL notices; vendor/libftdi includes
its copyright/license files. Runtime libftdi/libusb libraries are supplied by
the operating system. fusepy 3.0.1 retains its ISC license in vendor/fuse.py;
the source archive is included.

The Altirra IPC helper and Python client originate in AtariVMem/MegaCart512,
GPL-3.0-only. Helper source and executable are supplied together. Altirra itself,
Atari OS ROMs and Wine are not bundled. Altirra's built-in LLE OS is used for tests.

New direct SIO, CLI, test model, emulator harness and documentation are included
under GPL-3.0-only. Test logs and journals may contain disk/file contents and
must not be treated as distributable program source.
