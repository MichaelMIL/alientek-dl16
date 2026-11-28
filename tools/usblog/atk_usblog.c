/*
 * atk_usblog.c — LD_PRELOAD shim that logs every bulk OUT transfer an application sends
 * (e.g. the vendor app ATK-Logic), without root and without usbmon.
 *
 *   gcc -shared -fPIC -O2 -o atk_usblog.so atk_usblog.c -ldl
 *   ATK_USBLOG=/tmp/atk_out.log LD_PRELOAD=$PWD/atk_usblog.so ./ATK-Logic.sh
 *
 * Each line: <unix time> <endpoint> <length> <hex bytes>
 * Decode the 2048-byte FPGA commands with atk.protocol.parse_fpga_command().
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>
#include <pthread.h>
#include <sys/time.h>
#include <libusb-1.0/libusb.h>

static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static FILE *out;

static void log_buf(unsigned char ep, const unsigned char *buf, int len) {
    if (!buf || len <= 0 || (ep & 0x80))   /* OUT direction only */
        return;
    pthread_mutex_lock(&lock);
    if (!out) {
        const char *path = getenv("ATK_USBLOG");
        out = fopen(path ? path : "atk_usblog.txt", "a");
    }
    if (out) {
        struct timeval tv;
        gettimeofday(&tv, NULL);
        fprintf(out, "%ld.%06ld %02x %d ", (long)tv.tv_sec, (long)tv.tv_usec, ep, len);
        for (int i = 0; i < len; i++)
            fprintf(out, "%02x", buf[i]);
        fputc('\n', out);
        fflush(out);
    }
    pthread_mutex_unlock(&lock);
}

int libusb_submit_transfer(struct libusb_transfer *t) {
    static int (*real)(struct libusb_transfer *);
    if (!real)
        real = dlsym(RTLD_NEXT, "libusb_submit_transfer");
    if (t && (t->type == LIBUSB_TRANSFER_TYPE_BULK || t->type == LIBUSB_TRANSFER_TYPE_INTERRUPT))
        log_buf(t->endpoint, t->buffer, t->length);
    return real(t);
}

int libusb_bulk_transfer(libusb_device_handle *h, unsigned char ep, unsigned char *data,
                         int length, int *transferred, unsigned int timeout) {
    static int (*real)(libusb_device_handle *, unsigned char, unsigned char *, int, int *, unsigned int);
    if (!real)
        real = dlsym(RTLD_NEXT, "libusb_bulk_transfer");
    log_buf(ep, data, length);
    return real(h, ep, data, length, transferred, timeout);
}

int libusb_interrupt_transfer(libusb_device_handle *h, unsigned char ep, unsigned char *data,
                              int length, int *transferred, unsigned int timeout) {
    static int (*real)(libusb_device_handle *, unsigned char, unsigned char *, int, int *, unsigned int);
    if (!real)
        real = dlsym(RTLD_NEXT, "libusb_interrupt_transfer");
    log_buf(ep, data, length);
    return real(h, ep, data, length, transferred, timeout);
}
