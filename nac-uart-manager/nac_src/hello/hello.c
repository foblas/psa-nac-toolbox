/* nac-hello: toolchain check. Run it on the NAC: it prints the kernel it
 * runs on. If it starts, the compiler flags in the Makefile are right. */
#include <stdio.h>
#include <sys/utsname.h>

#ifndef VERSION
#define VERSION "dev"
#endif

int main(void)
{
    struct utsname u;
    uname(&u);
    printf("nac-hello %s: static ARM binary running on %s %s %s\n", VERSION, u.nodename, u.release, u.machine);
    return 0;
}
