/*
 * atk_usbtrace.c — LD_PRELOAD shim that logs every libusb call an application makes towards the
 * device: bulk OUT (first 12 bytes) and IN (length, timeout, result), control transfers,
 * open / claim / release / alt setting / clear halt / reset. Unlike atk_usblog.c it also shows
 * the reads and the timing — e.g. how ATK-Logic keeps the analyzer awake (docs/hardware.md).
 *
 *   gcc -shared -fPIC -O2 -o atk_usbtrace.so atk_usbtrace.c -ldl
 *   ATK_USBTRACE=/tmp/trace.txt LD_PRELOAD=$PWD/atk_usbtrace.so ./ATK-Logic.sh
 *
 * (Python's usb1 loads libusb through ctypes and bypasses LD_PRELOAD: wrap the handle's
 * bulkWrite/bulkRead there instead.)
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>
#include <stdarg.h>
#include <pthread.h>
#include <sys/time.h>
#include <libusb-1.0/libusb.h>
static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static FILE *out;
static void logf_(const char *fmt, ...) {
    pthread_mutex_lock(&lock);
    if (!out) { const char *p = getenv("ATK_USBTRACE"); out = fopen(p ? p : "usbtrace.txt", "a"); }
    if (out) {
        struct timeval tv; gettimeofday(&tv, NULL);
        fprintf(out, "%ld.%06ld ", (long)tv.tv_sec, (long)tv.tv_usec);
        va_list ap; va_start(ap, fmt); vfprintf(out, fmt, ap); va_end(ap);
        fputc('\n', out); fflush(out);
    }
    pthread_mutex_unlock(&lock);
}
#define REAL(name, ret, ...) static ret (*real)(__VA_ARGS__); if (!real) real = dlsym(RTLD_NEXT, #name);
static void hex8(char *s, const unsigned char *b, int n) { int k = n < 12 ? n : 12; for (int i = 0; i < k; i++) sprintf(s + 2*i, "%02x", b[i]); s[2*k] = 0; }
int libusb_submit_transfer(struct libusb_transfer *t) {
    REAL(libusb_submit_transfer, int, struct libusb_transfer *)
    char h[32] = "";
    if (t && !(t->endpoint & 0x80) && t->buffer) hex8(h, t->buffer, t->length);
    if (t && t->type == LIBUSB_TRANSFER_TYPE_CONTROL && t->buffer)
        logf_("SUBMIT ctrl req=%02x %02x val=%02x%02x idx=%02x%02x len=%d", t->buffer[0], t->buffer[1], t->buffer[3], t->buffer[2], t->buffer[5], t->buffer[4], t->length);
    else if (t)
        logf_("SUBMIT type=%d ep=%02x len=%d timeout=%u %s", t->type, t->endpoint, t->length, t->timeout, h);
    return real(t);
}
int libusb_bulk_transfer(libusb_device_handle *d, unsigned char ep, unsigned char *b, int n, int *x, unsigned int to) {
    REAL(libusb_bulk_transfer, int, libusb_device_handle *, unsigned char, unsigned char *, int, int *, unsigned int)
    char h[32] = ""; if (!(ep & 0x80) && b) hex8(h, b, n);
    int r = real(d, ep, b, n, x, to);
    logf_("BULK ep=%02x len=%d timeout=%u -> %d got=%d %s", ep, n, to, r, x ? *x : -1, h);
    return r;
}
int libusb_control_transfer(libusb_device_handle *d, uint8_t rt, uint8_t rq, uint16_t v, uint16_t i, unsigned char *b, uint16_t n, unsigned int to) {
    REAL(libusb_control_transfer, int, libusb_device_handle *, uint8_t, uint8_t, uint16_t, uint16_t, unsigned char *, uint16_t, unsigned int)
    int r = real(d, rt, rq, v, i, b, n, to);
    logf_("CTRL rt=%02x rq=%02x val=%04x idx=%04x len=%d -> %d", rt, rq, v, i, n, r);
    return r;
}
int libusb_claim_interface(libusb_device_handle *d, int i) { REAL(libusb_claim_interface, int, libusb_device_handle *, int) int r = real(d, i); logf_("CLAIM %d -> %d", i, r); return r; }
int libusb_release_interface(libusb_device_handle *d, int i) { REAL(libusb_release_interface, int, libusb_device_handle *, int) logf_("RELEASE %d", i); return real(d, i); }
int libusb_set_configuration(libusb_device_handle *d, int c) { REAL(libusb_set_configuration, int, libusb_device_handle *, int) logf_("SETCONF %d", c); return real(d, c); }
int libusb_set_interface_alt_setting(libusb_device_handle *d, int i, int a) { REAL(libusb_set_interface_alt_setting, int, libusb_device_handle *, int, int) logf_("ALT %d %d", i, a); return real(d, i, a); }
int libusb_clear_halt(libusb_device_handle *d, unsigned char ep) { REAL(libusb_clear_halt, int, libusb_device_handle *, unsigned char) logf_("CLEARHALT %02x", ep); return real(d, ep); }
int libusb_reset_device(libusb_device_handle *d) { REAL(libusb_reset_device, int, libusb_device_handle *) logf_("RESET"); return real(d); }
int libusb_open(libusb_device *dev, libusb_device_handle **h) { REAL(libusb_open, int, libusb_device *, libusb_device_handle **) int r = real(dev, h); logf_("OPEN -> %d", r); return r; }
void libusb_close(libusb_device_handle *h) { REAL(libusb_close, void, libusb_device_handle *) logf_("CLOSE"); real(h); }
