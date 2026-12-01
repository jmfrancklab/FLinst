/* Guard bytes catch over-copying acquisitions smaller than one USB packet. */
#include <assert.h>
#include <stdarg.h>
#include <stdlib.h>
#include <string.h>
#include "if.h"
#include "usb.h"
int pid_list[128];
static int reads;
void _debug(unsigned int severity, const char *function, unsigned int line,
            const char *format, ...) { }
unsigned int reg_read(unsigned int address) { return 0; }
int os_usb_write(int device, int pipe, const void *data, int size) { return 0; }
int os_usb_read(int device, int pipe, void *data, int size) {
    for (int i = 0; i < size; ++i)
        ((unsigned char *)data)[i] = (unsigned char)((reads - 2) * 512 + i - 8);
    ++reads;
    return 0;
}
int main(void) {
    int lengths[] = {8, 16, 496, 504, 512, 520, 1024};
    for (int t = 0; t < 7; ++t) {
        int length = lengths[t];
        unsigned char *guard = malloc(length + 16);
        memset(guard, 0xa5, length + 16);
        reads = 0;
        assert(usb_read_ram(BANK_DATARAM, 0, length, (char *)guard + 8) >= 0);
        for (int i = 0; i < 8; ++i) {
            assert(guard[i] == 0xa5);
            assert(guard[8 + length + i] == 0xa5);
        }
        for (int i = 0; i < length; ++i) assert(guard[8 + i] == (unsigned char)i);
        free(guard);
    }
}
