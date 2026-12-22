"""The headers of C, C++ and POSIX, which some libraries have copies of."""

STANDARD = {
    *(f"{n}.h" for n in """assert complex ctype errno fenv float inttypes iso646 limits locale math
    setjmp signal stdalign stdarg stdatomic stdbool stddef stdint stdio stdlib stdnoreturn string
    strings tgmath threads time uchar wchar wctype unistd fcntl pthread dirent poll sched termios
    syslog netdb pwd grp dlfcn getopt glob fnmatch regex semaphore spawn utime ucontext iconv
    langinfo libgen memory malloc alloca direct io process windows winsock2 ws2tcpip config version
    types utils util common debug log platform test""".split()),
    *(f"sys/{n}.h" for n in """types stat time socket mman wait ioctl select resource un uio param
    epoll event file ipc msg sem shm statvfs times utsname sysctl random cdefs""".split()),
    *(f"netinet/{n}.h" for n in "in tcp udp ip ip_icmp".split()),
    "arpa/inet.h", "net/if.h",
}  # fmt: skip
