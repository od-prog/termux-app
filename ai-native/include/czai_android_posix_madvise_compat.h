#pragma once

#if defined(__ANDROID__) && __ANDROID_API__ < 23
#include <errno.h>
#include <sys/mman.h>

#ifndef POSIX_MADV_NORMAL
#define POSIX_MADV_NORMAL MADV_NORMAL
#endif
#ifndef POSIX_MADV_RANDOM
#define POSIX_MADV_RANDOM MADV_RANDOM
#endif
#ifndef POSIX_MADV_SEQUENTIAL
#define POSIX_MADV_SEQUENTIAL MADV_SEQUENTIAL
#endif
#ifndef POSIX_MADV_WILLNEED
#define POSIX_MADV_WILLNEED MADV_WILLNEED
#endif
#ifndef POSIX_MADV_DONTNEED
#define POSIX_MADV_DONTNEED MADV_DONTNEED
#endif

static inline int posix_madvise(void* addr, size_t length, int advice) {
    return madvise(addr, length, advice) == 0 ? 0 : errno;
}
#endif
