/* Link-time stand-ins for the NAC's libc.so.6, libdl.so.2 and libpthread.so.0:
 * only the names libnac-aanav.so and libnac-aawifi.so use, so the build needs nothing from the
 * firmware and can't pick up a symbol version newer than the NAC's glibc 2.18.
 * Built three times, once per soname (-DSTUB_LIBC, -DSTUB_LIBDL,
 * -DSTUB_LIBPTHREAD); at run time the NAC's real libraries are used. Never
 * called, so no headers and no real signatures. */
#define STUB(name) \
    void name(void); \
    void name(void) {}

#ifdef STUB_LIBC
STUB(socket)
STUB(sendto)
STUB(open)
STUB(read)
STUB(write)
STUB(close)
STUB(access)
STUB(getenv)
STUB(memcpy)
STUB(memset)
STUB(memcmp)
STUB(rename)
STUB(strcpy)
STUB(strlen)
STUB(strncmp)
STUB(snprintf)
STUB(vsnprintf)
STUB(clock_gettime)
STUB(usleep)
/* also for libnac-aawifi.so (aawifi/hook.c) */
STUB(bind)
STUB(listen)
STUB(accept)
STUB(setsockopt)
STUB(poll)
STUB(recv)
STUB(send)
STUB(mprotect)
STUB(sysconf)
STUB(strstr)
STUB(__errno_location)
STUB(ioctl)
STUB(lseek)
STUB(sleep)
/* also for libnac-aafs.so (aafs/aafs.c) */
STUB(getpid)
STUB(setenv)
STUB(unsetenv)
STUB(strcspn)
STUB(strcmp)
STUB(readlink)
/* lanes experiment (aanav.c) */
STUB(dl_iterate_phdr)
STUB(memmove)
#endif

#ifdef STUB_LIBDL
STUB(dlsym)
#endif

#ifdef STUB_LIBPTHREAD
STUB(pthread_mutex_lock)
STUB(pthread_mutex_unlock)
STUB(pthread_create)
STUB(pthread_attr_init)
STUB(pthread_attr_setdetachstate)
STUB(pthread_attr_destroy)
#endif
