/* Runs the NAC's own programs (child.h). */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <sys/wait.h>
#include <unistd.h>

#include "child.h"

pid_t child_start(const char *program, char *const argv[], int out, int nice)
{
    pid_t pid = fork();
    if (pid != 0)
        return pid;
    /* only async-signal-safe calls: the service has other threads */
    prctl(PR_SET_PDEATHSIG, SIGTERM);
    int null = open("/dev/null", O_RDWR);
    if (out >= 0)
        dup2(out, 1);
    else if (null >= 0)
        dup2(null, 1);
    if (null >= 0) {
        dup2(null, 0);
        dup2(null, 2);
    }
    for (int fd = 3; fd < 1024; fd++)
        close(fd);
    if (nice)
        setpriority(PRIO_PROCESS, 0, nice);
    execv(program, argv);
    _exit(127);
}

int child_wait(pid_t pid, int seconds)
{
    int status = 0;
    for (int i = 0; pid > 0; i++) {
        pid_t got = waitpid(pid, &status, WNOHANG);
        if (got == pid)
            return WIFEXITED(status) ? WEXITSTATUS(status) : -1;
        if (got < 0 && errno != EINTR)
            return -1;
        if (i >= seconds * 20) {
            kill(pid, SIGKILL);
            while (waitpid(pid, &status, 0) < 0 && errno == EINTR)
                ;
            return -1;
        }
        usleep(50 * 1000);
    }
    return -1;
}

int child_ended(pid_t pid)
{
    siginfo_t info;
    info.si_pid = 0;
    return waitid(P_PID, (id_t)pid, &info, WEXITED | WNOHANG | WNOWAIT) != 0 || info.si_pid == pid;
}

int child_run(const char *program, char *const argv[], int out, int nice, int seconds)
{
    return child_wait(child_start(program, argv, out, nice), seconds);
}
