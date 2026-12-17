/* Native AppDir entry point: use only the interpreter next to this binary.
 * Do not change PATH, LD_LIBRARY_PATH or the working directory of the terminal. */
#define _GNU_SOURCE
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

int main(int argc, char **argv) {
    char *root = realpath("/proc/self/exe", NULL);
    if (!root || !strrchr(root, '/')) {
        perror("Vulporyn: /proc/self/exe");
        return 126;
    }
    *strrchr(root, '/') = '\0';
    char **args = calloc((size_t)argc + 3, sizeof(*args));
    if (!args || asprintf(&args[0], "%s/usr/bin/python3.12", root) < 0 ||
        asprintf(&args[2], "%s/usr/share/vulporyn/bootstrap.py", root) < 0) {
        perror("Vulporyn: AppDir");
        return 126;
    }
    args[1] = "-ISB";
    for (int i = 1; i < argc; ++i) args[i + 2] = argv[i];
    execv(args[0], args);
    perror("Vulporyn: Python");
    return 126;
}
