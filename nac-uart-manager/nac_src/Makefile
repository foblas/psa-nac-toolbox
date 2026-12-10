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
PROGRAMS := $(OUT)/nac-topswipe $(OUT)/nac-hello $(OUT)/nac-vucspy $(OUT)/nac-dbusmon $(OUT)/nac-liveview $(OUT)/nac-appserver $(OUT)/nac-urlpsa \
            $(OUT)/libnac-aanav.so $(OUT)/nac-aanavmon $(OUT)/nac-aawifi $(OUT)/libnac-aawifi.so $(OUT)/nac-clustertest \
            $(OUT)/libnac-aafs.so

TOPSWIPE_SRC := topswipe/topswipe.c topswipe/gesture.c
TOPSWIPE_HDR := topswipe/gesture.h
LIVEVIEW_SRC := liveview/liveview.c liveview/deflate.c
LIVEVIEW_HDR := liveview/deflate.h
BLUETOOTH_SRC := appserver/elm327.c appserver/elm327_api.c appserver/elm327_diag.c appserver/elm327_psa.c appserver/elm327_link.c appserver/bluetooth.c dbusmon/wire.c
BLUETOOTH_HDR := appserver/elm327.h appserver/elm327_api.h appserver/elm327_diag.h appserver/elm327_psa.h appserver/elm327_link.h appserver/bluetooth.h dbusmon/wire.h
APPSERVER_C   := appserver/appserver.c appserver/hash.c appserver/fetch.c appserver/spy.c appserver/frames.c appserver/nav.c appserver/cluster.c appserver/media.c appserver/settings.c $(BLUETOOTH_SRC)
APPSERVER_HDR := appserver/hash.h appserver/fetch.h appserver/spy.h appserver/frames.h appserver/nav.h appserver/cluster.h appserver/media.h appserver/settings.h $(BLUETOOTH_HDR)
APPSERVER_ARM_OBJ  := $(patsubst %,$(OUT)/arm/%.o,$(APPSERVER_C))
APPSERVER_HOST_OBJ := $(patsubst %,$(OUT)/host/%.o,$(APPSERVER_C))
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

$(OUT)/nac-aawifi: aawifi/aawifi.c dbusmon/wire.c dbusmon/wire.h | $(OUT)
	$(CC) $(NAC_CFLAGS) -o $@ aawifi/aawifi.c dbusmon/wire.c
	$(STRIP) $@

$(OUT)/nac-dbusmon: dbusmon/dbusmon.c dbusmon/wire.c dbusmon/wire.h | $(OUT)
	$(CC) $(NAC_CFLAGS) -o $@ dbusmon/dbusmon.c dbusmon/wire.c
	$(STRIP) $@

$(OUT)/nac-liveview: $(LIVEVIEW_SRC) $(LIVEVIEW_HDR) | $(OUT)
	$(CC) $(NAC_CFLAGS) -pthread -o $@ $(LIVEVIEW_SRC)
	$(STRIP) $@

$(OUT)/arm/%.c.o: %.c $(APPSERVER_HDR)
	mkdir -p $(dir $@)
	$(CC) $(CFLAGS) $(ARCH_FLAGS) -DVERSION=\"$(VERSION)\" -pthread -c -o $@ $<

$(OUT)/nac-appserver: $(APPSERVER_ARM_OBJ) | $(OUT)
	$(CC) $(ARCH_FLAGS) -static -pthread -o $@ $(APPSERVER_ARM_OBJ)
	$(STRIP) $@

# nac-clustertest: a manual cluster-export test tool (SENSOR_INJECT_44.md). It
# reuses the appserver's media frame (cluster.c) so what it sends matches the
# Android Auto track; links the same files as the test_cluster unit test.
CLUSTERTEST_SRC := clustertest/clustertest.c appserver/cluster.c appserver/nav.c appserver/media.c appserver/hash.c dbusmon/wire.c
$(OUT)/nac-clustertest: $(CLUSTERTEST_SRC) $(APPSERVER_HDR) | $(OUT)
	$(CC) $(NAC_CFLAGS) -pthread -o $@ $(CLUSTERTEST_SRC)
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

# libnac-aanav.so: an LD_PRELOAD hook for the NAC's Android Auto service (see
# ANDROID_AUTO.md). A shared library inside a firmware process can't carry its
# own libc, so it links against stubs with the NAC's sonames (aanav/lib_stub.c);
# the NAC's ld.so binds it to the real libc, libdl and libpthread.
AANAV_STUBS := $(OUT)/stub/libc.so.6 $(OUT)/stub/libdl.so.2 $(OUT)/stub/libpthread.so.0
$(OUT)/stub/libc.so.6: aanav/lib_stub.c | $(OUT)
	mkdir -p $(OUT)/stub
	$(CC) $(ARCH_FLAGS) -O2 -shared -fPIC -nostdlib -fno-builtin -w -DSTUB_LIBC -Wl,-soname,libc.so.6 -o $@ $<
$(OUT)/stub/libdl.so.2: aanav/lib_stub.c | $(OUT)
	mkdir -p $(OUT)/stub
	$(CC) $(ARCH_FLAGS) -O2 -shared -fPIC -nostdlib -fno-builtin -w -DSTUB_LIBDL -Wl,-soname,libdl.so.2 -o $@ $<
$(OUT)/stub/libpthread.so.0: aanav/lib_stub.c | $(OUT)
	mkdir -p $(OUT)/stub
	$(CC) $(ARCH_FLAGS) -O2 -shared -fPIC -nostdlib -fno-builtin -w -DSTUB_LIBPTHREAD -Wl,-soname,libpthread.so.0 -o $@ $<

$(OUT)/libnac-aanav.so: aanav/aanav.c aanav/navpb.c aanav/navpb.h $(AANAV_STUBS) | $(OUT)
	$(CC) $(CFLAGS) $(ARCH_FLAGS) -DVERSION=\"$(VERSION)\" -fPIC -shared -fno-stack-protector \
	  -U_FORTIFY_SOURCE -D_FORTIFY_SOURCE=0 -U_TIME_BITS -U_FILE_OFFSET_BITS -nostdlib \
	  -o $@ aanav/aanav.c aanav/navpb.c -L$(OUT)/stub -l:libc.so.6 -l:libdl.so.2 -l:libpthread.so.0 -lgcc \
	  -Wl,-soname,libnac-aanav.so -Wl,--hash-style=sysv -Wl,-z,now -Wl,-z,defs
	$(STRIP) --strip-unneeded $@

# libnac-aawifi.so: wireless Android Auto research (AA_WIRELESS.md), preloaded
# next to libnac-aanav.so; built the same way.
$(OUT)/libnac-aawifi.so: aawifi/hook.c $(AANAV_STUBS) | $(OUT)
	$(CC) $(CFLAGS) $(ARCH_FLAGS) -fPIC -shared -fno-stack-protector \
	  -U_FORTIFY_SOURCE -D_FORTIFY_SOURCE=0 -U_TIME_BITS -U_FILE_OFFSET_BITS -nostdlib \
	  -o $@ aawifi/hook.c -L$(OUT)/stub -l:libc.so.6 -l:libdl.so.2 -l:libpthread.so.0 -lgcc \
	  -Wl,-soname,libnac-aawifi.so -Wl,--hash-style=sysv -Wl,-z,now -Wl,-z,defs
	$(STRIP) --strip-unneeded $@

# libnac-aafs.so: Android Auto full screen (AA_FULLSCREEN.md), preloaded into
# AndroidAutoApp by start.d/64-aafs.sh; built the same way.
$(OUT)/libnac-aafs.so: aafs/aafs.c $(AANAV_STUBS) | $(OUT)
	$(CC) $(CFLAGS) $(ARCH_FLAGS) -fPIC -shared -fno-stack-protector \
	  -U_FORTIFY_SOURCE -D_FORTIFY_SOURCE=0 -U_TIME_BITS -U_FILE_OFFSET_BITS -nostdlib \
	  -o $@ aafs/aafs.c -L$(OUT)/stub -l:libc.so.6 -l:libdl.so.2 -lgcc \
	  -Wl,-soname,libnac-aafs.so -Wl,--hash-style=sysv -Wl,-z,now -Wl,-z,defs
	$(STRIP) --strip-unneeded $@

$(OUT)/nac-aanavmon: aanav/aanavmon.c | $(OUT)
	$(CC) $(NAC_CFLAGS) -o $@ aanav/aanavmon.c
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

$(OUT)/appserver-host: $(APPSERVER_HOST_OBJ) | $(OUT)
	$(HOSTCC) -pthread -o $@ $(APPSERVER_HOST_OBJ)

$(OUT)/vucspy-host: vucspy/vucspy.c | $(OUT)
	$(HOSTCC) $(CFLAGS) -o $@ $<

$(OUT)/aanavmon-host: aanav/aanavmon.c | $(OUT)
	$(HOSTCC) $(CFLAGS) -o $@ $<

$(OUT)/test_navpb: aanav/test_navpb.c aanav/navpb.c aanav/navpb.h | $(OUT)
	$(HOSTCC) $(CFLAGS) -o $@ aanav/test_navpb.c aanav/navpb.c

$(OUT)/test_urlpsa: urlpsa/test_urlpsa.c urlpsa/parse.c $(URLPSA_HDR) | $(OUT)
	$(HOSTCC) $(CFLAGS) -o $@ urlpsa/test_urlpsa.c urlpsa/parse.c

$(OUT)/test_elm327: appserver/test_elm327.c $(BLUETOOTH_SRC) $(BLUETOOTH_HDR) | $(OUT)
	$(HOSTCC) $(CFLAGS) -o $@ appserver/test_elm327.c $(BLUETOOTH_SRC)

$(OUT)/test_cluster: appserver/test_cluster.c appserver/cluster.c appserver/nav.c appserver/media.c appserver/hash.c dbusmon/wire.c \
                     appserver/cluster.h appserver/nav.h appserver/media.h dbusmon/wire.h | $(OUT)
	$(HOSTCC) $(CFLAGS) -pthread -o $@ appserver/test_cluster.c appserver/cluster.c appserver/nav.c appserver/media.c appserver/hash.c dbusmon/wire.c

$(OUT)/test_media: appserver/test_media.c appserver/media.c appserver/hash.c dbusmon/wire.c appserver/media.h dbusmon/wire.h | $(OUT)
	$(HOSTCC) $(CFLAGS) -pthread -o $@ appserver/test_media.c appserver/media.c appserver/hash.c dbusmon/wire.c

test: $(OUT)/test_topswipe $(OUT)/test_deflate $(OUT)/liveview-host $(OUT)/appserver-host $(OUT)/vucspy-host $(OUT)/aanavmon-host $(OUT)/test_urlpsa $(OUT)/test_elm327 $(OUT)/test_cluster $(OUT)/test_media $(OUT)/test_navpb
	$(OUT)/test_topswipe
	python3 liveview/test_liveview.py $(OUT)
	python3 appserver/test_appserver.py $(OUT)
	$(OUT)/test_urlpsa
	$(OUT)/test_elm327
	$(OUT)/test_cluster
	$(OUT)/test_media
	$(OUT)/test_navpb

clean:
	rm -rf $(OUT)
