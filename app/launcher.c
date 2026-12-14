// Tiny launcher for "PTT Dictate.app": runs menubar.py with the project's venv Python.
//
// Python runs as a child process rather than replacing this one, so macOS attributes
// the Microphone / Accessibility / Input Monitoring permissions to the app bundle.
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/wait.h>

extern char **environ;
static pid_t child = 0;

static void forward(int sig) {
    if (child > 0) kill(child, sig);
}

int main(void) {
    // Apps launched from Finder get a minimal PATH; whisper-cli lives in Homebrew.
    setenv("PATH", "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin", 1);
    setenv("PYTHONUNBUFFERED", "1", 1);
    char *argv[] = {PYTHON, SCRIPT, NULL};
    if (posix_spawn(&child, PYTHON, NULL, NULL, argv, environ) != 0) {
        perror("posix_spawn " PYTHON);
        return 1;
    }
    signal(SIGTERM, forward);
    signal(SIGINT, forward);
    signal(SIGHUP, forward);
    int status = 0;
    while (waitpid(child, &status, 0) < 0) {}
    return WIFEXITED(status) ? WEXITSTATUS(status) : 1;
}
