# Builds the programs that run on the NAC (see BUILD.md).
#   make            cross-compile everything into out/
#   make test       build and run the unit tests natively (on the build machine)
#   make VERSION=x  stamp the programs with a version (tools/build_nac.py passes the git commit)

CROSS     ?= arm-linux-gnueabihf-
CC        := $(CROSS)gcc
STRIP     := $(CROSS)strip
HOSTCC    ?= gcc
VERSION   ?= dev

# The NAC: i.MX6 (ARMv7, VFPv3, hard-float). Static, because its glibc (2.18)
# is far older than the build machine's.
ARCH_FLAGS := -march=armv7-a -mfpu=vfpv3-d16 -mfloat-abi=hard
CFLAGS     ?= -O2 -std=gnu99 -Wall -Wextra -Werror
NAC_CFLAGS := $(CFLAGS) $(ARCH_FLAGS) -static -DVERSION=\"$(VERSION)\"

OUT := out
PROGRAMS := $(OUT)/nac-topswipe $(OUT)/nac-hello $(OUT)/nac-vucspy $(OUT)/nac-dbusmon

TOPSWIPE_SRC := topswipe/topswipe.c topswipe/gesture.c
TOPSWIPE_HDR := topswipe/gesture.h

.PHONY: all test clean

all: $(PROGRAMS)

$(OUT):
	mkdir -p $@

$(OUT)/nac-topswipe: $(TOPSWIPE_SRC) $(TOPSWIPE_HDR) | $(OUT)
	$(CC) $(NAC_CFLAGS) -Itopswipe -o $@ $(TOPSWIPE_SRC)
	$(STRIP) $@

$(OUT)/nac-hello: hello/hello.c | $(OUT)
	$(CC) $(NAC_CFLAGS) -o $@ $<
	$(STRIP) $@

$(OUT)/nac-vucspy: vucspy/vucspy.c | $(OUT)
	$(CC) $(NAC_CFLAGS) -o $@ $<
	$(STRIP) $@

$(OUT)/nac-dbusmon: dbusmon/dbusmon.c | $(OUT)
	$(CC) $(NAC_CFLAGS) -o $@ $<
	$(STRIP) $@

# Unit tests: the device-independent parts, built for the build machine itself
$(OUT)/test_topswipe: topswipe/test_topswipe.c topswipe/gesture.c $(TOPSWIPE_HDR) | $(OUT)
	$(HOSTCC) $(CFLAGS) -Itopswipe -o $@ topswipe/test_topswipe.c topswipe/gesture.c

test: $(OUT)/test_topswipe
	$(OUT)/test_topswipe

clean:
	rm -rf $(OUT)
