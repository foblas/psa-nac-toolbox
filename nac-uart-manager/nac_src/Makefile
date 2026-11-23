# Builds the programs that run on the NAC (see BUILD.md).
#   make            cross-compile everything into out/
#   make test       build and run the unit tests natively (on the build machine)
#   make VERSION=x  stamp the programs with a version (tools/build_nac.py passes the git commit)

CROSS     ?= arm-linux-gnueabihf-
CC        := $(CROSS)gcc
CXX       := $(CROSS)g++
STRIP     := $(CROSS)strip
HOSTCC    ?= gcc
HOSTCXX   ?= g++
VERSION   ?= dev

# The NAC: i.MX6 (ARMv7, VFPv3, hard-float). Static, because its glibc (2.18)
# is far older than the build machine's.
ARCH_FLAGS := -march=armv7-a -mfpu=vfpv3-d16 -mfloat-abi=hard
CFLAGS     ?= -O2 -std=gnu99 -Wall -Wextra -Werror
NAC_CFLAGS := $(CFLAGS) $(ARCH_FLAGS) -static -DVERSION=\"$(VERSION)\"

OUT := out
PROGRAMS := $(OUT)/nac-topswipe $(OUT)/nac-hello $(OUT)/nac-vucspy $(OUT)/nac-dbusmon $(OUT)/nac-liveview $(OUT)/nac-appserver $(OUT)/nac-urlpsa

TOPSWIPE_SRC := topswipe/topswipe.c topswipe/gesture.c
TOPSWIPE_HDR := topswipe/gesture.h
LIVEVIEW_SRC := liveview/liveview.c liveview/deflate.c
LIVEVIEW_HDR := liveview/deflate.h
APPSERVER_C   := appserver/appserver.c appserver/hash.c appserver/fetch.c appserver/spy.c appserver/frames.c
# The car state: the bridge's own AEE2010 handlers, copied into bridge/ by
# tools/update_bridge_src.py (bridge/SOURCE.txt says from which commit).
APPSERVER_CXX := appserver/carstate.cpp bridge/src/Protocol/AEE2010/Handlers/AAS/MessageHandler_0E1_2010.cpp
APPSERVER_HDR := appserver/hash.h appserver/fetch.h appserver/spy.h appserver/carstate.h appserver/frames.h bridge/SOURCE.txt
# C++ for the bridge's code: its headers warn (unused static functions...), so no -Werror
CXXFLAGS_BRIDGE := -O2 -std=gnu++17 -Wall -Wextra -Wno-unused-function -Wno-unused-parameter \
                   -Wno-missing-field-initializers -DPLATFORM_NATIVE -Ibridge/src
APPSERVER_ARM_OBJ  := $(patsubst %,$(OUT)/arm/%.o,$(APPSERVER_C) $(APPSERVER_CXX))
APPSERVER_HOST_OBJ := $(patsubst %,$(OUT)/host/%.o,$(APPSERVER_C) $(APPSERVER_CXX))
URLPSA_SRC := urlpsa/urlpsa.c urlpsa/parse.c
URLPSA_HDR := urlpsa/parse.h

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

$(OUT)/nac-liveview: $(LIVEVIEW_SRC) $(LIVEVIEW_HDR) | $(OUT)
	$(CC) $(NAC_CFLAGS) -pthread -o $@ $(LIVEVIEW_SRC)
	$(STRIP) $@

$(OUT)/arm/%.c.o: %.c $(APPSERVER_HDR)
	mkdir -p $(dir $@)
	$(CC) $(CFLAGS) $(ARCH_FLAGS) -DVERSION=\"$(VERSION)\" -pthread -c -o $@ $<

$(OUT)/arm/%.cpp.o: %.cpp $(APPSERVER_HDR)
	mkdir -p $(dir $@)
	$(CXX) $(CXXFLAGS_BRIDGE) $(ARCH_FLAGS) -c -o $@ $<

$(OUT)/nac-appserver: $(APPSERVER_ARM_OBJ) | $(OUT)
	$(CXX) $(ARCH_FLAGS) -static -pthread -o $@ $(APPSERVER_ARM_OBJ)
	$(STRIP) $@

# nac-urlpsa is the exception: dynamically linked against the NAC's own
# persistence library (no static version exists). It uses no libc (the build
# machine's is too new) and links against a stub with the same soname; the NAC's
# ld.so loads the real library and its libc.
$(OUT)/stub/libpersistence_client_library.so.7: urlpsa/pcl_stub.c | $(OUT)
	mkdir -p $(OUT)/stub
	$(CC) $(ARCH_FLAGS) -O2 -shared -fPIC -nostdlib -Wl,-soname,libpersistence_client_library.so.7 -o $@ $<

$(OUT)/nac-urlpsa: $(URLPSA_SRC) $(URLPSA_HDR) $(OUT)/stub/libpersistence_client_library.so.7 | $(OUT)
	$(CC) $(CFLAGS) $(ARCH_FLAGS) -DVERSION=\"$(VERSION)\" -ffreestanding -fno-stack-protector -fno-pie -no-pie \
	  -nostdlib -nostartfiles -o $@ $(URLPSA_SRC) -L$(OUT)/stub -l:libpersistence_client_library.so.7 -lgcc \
	  -Wl,--dynamic-linker=/lib/ld-linux-armhf.so.3 -Wl,--hash-style=sysv
	$(STRIP) $@

# Unit tests: the device-independent parts, built for the build machine itself
$(OUT)/test_topswipe: topswipe/test_topswipe.c topswipe/gesture.c $(TOPSWIPE_HDR) | $(OUT)
	$(HOSTCC) $(CFLAGS) -Itopswipe -o $@ topswipe/test_topswipe.c topswipe/gesture.c

$(OUT)/test_deflate: liveview/test_deflate.c liveview/deflate.c $(LIVEVIEW_HDR) | $(OUT)
	$(HOSTCC) $(CFLAGS) -o $@ liveview/test_deflate.c liveview/deflate.c

$(OUT)/liveview-host: $(LIVEVIEW_SRC) $(LIVEVIEW_HDR) | $(OUT)
	$(HOSTCC) $(CFLAGS) -pthread -o $@ $(LIVEVIEW_SRC)

$(OUT)/host/%.c.o: %.c $(APPSERVER_HDR)
	mkdir -p $(dir $@)
	$(HOSTCC) $(CFLAGS) -pthread -c -o $@ $<

$(OUT)/host/%.cpp.o: %.cpp $(APPSERVER_HDR)
	mkdir -p $(dir $@)
	$(HOSTCXX) $(CXXFLAGS_BRIDGE) -c -o $@ $<

$(OUT)/appserver-host: $(APPSERVER_HOST_OBJ) | $(OUT)
	$(HOSTCXX) -pthread -o $@ $(APPSERVER_HOST_OBJ)

$(OUT)/vucspy-host: vucspy/vucspy.c | $(OUT)
	$(HOSTCC) $(CFLAGS) -o $@ $<

$(OUT)/test_urlpsa: urlpsa/test_urlpsa.c urlpsa/parse.c $(URLPSA_HDR) | $(OUT)
	$(HOSTCC) $(CFLAGS) -o $@ urlpsa/test_urlpsa.c urlpsa/parse.c

test: $(OUT)/test_topswipe $(OUT)/test_deflate $(OUT)/liveview-host $(OUT)/appserver-host $(OUT)/vucspy-host $(OUT)/test_urlpsa
	$(OUT)/test_topswipe
	python3 liveview/test_liveview.py $(OUT)
	python3 appserver/test_appserver.py $(OUT)
	$(OUT)/test_urlpsa

clean:
	rm -rf $(OUT)
