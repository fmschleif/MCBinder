PYTHON ?= python3
CC ?= cc
ATASM ?= atasm
MINGW_CC ?= x86_64-w64-mingw32-gcc
USB_CFLAGS := $(shell pkg-config --cflags libusb-1.0)
USB_LIBS := $(shell pkg-config --libs libusb-1.0)
ASM_SOURCES := $(wildcard atari/*.asm)
REFERENCE_XEX := build/atari_read_sector.xex build/atari_write_sector.xex build/atari_read_sector_rle.xex build/atari_write_sector_rle.xex
.PHONY: all test check reference probe xex xex-check test-mount test-mc test-altirra ipc clean
all: build/lotharek-switch
build:
	mkdir -p $@
build/lotharek-switch: tools/lotharek-switch.c vendor/libftdi/include/ftdi.h | build
	$(CC) $(CPPFLAGS) $(CFLAGS) -O2 -Wall -Wextra -Ivendor/libftdi/include $(USB_CFLAGS) $< -o $@ $(LDFLAGS) -l:libftdi1.so.2 $(USB_LIBS)
build/atari_read_sector.xex: $(ASM_SOURCES) | build
	cd atari && $(ATASM) atari_read_sector.asm -o../$@ -l../build/labels.txt
build/atari_write_sector.xex: $(ASM_SOURCES) | build
	cd atari && $(ATASM) atari_read_sector.asm -dWRITEENABLE=1 -o../$@ -l../build/writer-labels.txt
build/atari_read_sector_rle.xex: $(ASM_SOURCES) | build
	cd atari && $(ATASM) atari_read_sector.asm -dPAYLOADRLE=1 -o../$@
build/atari_write_sector_rle.xex: $(ASM_SOURCES) | build
	cd atari && $(ATASM) atari_read_sector.asm -dPAYLOADRLE=1 -dWRITEENABLE=1 -o../$@
build/sio_probe.xex: atari/sio_probe.asm | build
	$(ATASM) $< -o$@
reference: $(REFERENCE_XEX)
probe: build/sio_probe.xex
xex: reference probe
xex-check: xex
	$(PYTHON) tools/verify_xex.py $(REFERENCE_XEX) build/sio_probe.xex
test: reference
	PYTHONPATH=.:core $(PYTHON) -m unittest discover -s tests -v
check: all xex-check test
test-mount:
	$(PYTHON) tools/test_mount.py
test-mc:
	$(PYTHON) tools/test_mc.py
test-altirra: probe
	$(PYTHON) tools/test_altirra.py --density sd
	$(PYTHON) tools/test_altirra.py --density ed
ipc:
	$(MINGW_CC) -O2 -Wall -Wextra tools/native/altirra_ipc.c -o tools/native/altirra_ipc.exe
clean:
	$(PYTHON) tools/clean.py
