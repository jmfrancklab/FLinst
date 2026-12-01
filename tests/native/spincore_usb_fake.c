/* Simulated SpinAPI for exercising the real USB C adapter and SWIG wrapper. */
#include <math.h>
#include <string.h>
#include "spinapi.h"
#include "caps.h"
BOARD_INFO board[32];
int cur_board;
int flinst_usb_failed;
static int calls[16], status = 1, address, offset;
static double programmed[4096][9];
void fake_reset(void) {
    memset(calls, 0, sizeof(calls));
    memset(programmed, 0, sizeof(programmed));
    status = 1; address = offset = flinst_usb_failed = 0;
}
int fake_calls(int index) { return calls[index]; }
double fake_instruction(int index, int field) { return programmed[index][field]; }
void fake_status(int value) { status = value; }
void fake_fail(void) { flinst_usb_failed = 1; }
int pb_count_boards(void) { ++calls[0]; return 1; }
int pb_select_board(int index) { cur_board = index; return index ? -1 : 0; }
int pb_init(void) {
    ++calls[1];
    memset(board, 0, sizeof(board));
    board[0].is_usb = board[0].is_radioprocessor = 1;
    board[0].supports_scan_segments = board[0].supports_dds_shape = 1;
    board[0].num_points = 262144;
    board[0].num_phase2 = 4;
    board[0].num_instructions = 4096;
    board[0].cic_max_decim = 1048575;
    board[0].firmware_id = 0xc0f;
    return 0;
}
void pb_core_clock(double clock) { board[0].clock = clock / 1000; }
int pb_set_defaults(void) { ++calls[2]; offset = 0; return 0; }
int pb_close(void) { ++calls[3]; return 0; }
int os_usb_close(void) { return 0; }
int pb_stop(void) { status = 1; ++calls[4]; return 0; }
int pb_read_status(void) { return status; }
const char *pb_get_error(void) { return "simulated failure"; }
int pb_start_programming(int device) {
    if (device == PULSE_PROGRAM) address = 0;
    return 0;
}
int pb_stop_programming(void) { return 0; }
int pb_set_freq(double freq) { return 0; }
int pb_set_phase(double phase) { return 0; }
int pb_set_amp(float amplitude, int reg) { return 0; }
int pb_set_num_points(int points) { return 0; }
int pb_set_scan_segments(int segments) { calls[5] = segments; return 0; }
int pb_scan_count(int reset) { return 0; }
int pb_setup_filters(double width, int scans, int cmd) {
    int decimation = (int)floor(75 / width / 8 + 0.5);
    return 8 * (decimation < 70 ? 70 : decimation);
}
int pb_inst_radio_shape(int freq, int cos, int sin, int phase, int tx,
    int reset, int acquire, int shape, int amp, int flags, int opcode,
    int data, double length) {
    double *row = programmed[address];
    row[0] = phase; row[1] = tx; row[2] = reset; row[3] = acquire;
    row[4] = flags; row[5] = opcode; row[6] = data; row[7] = length;
    return address++;
}
int pb_start(void) { ++calls[6]; return 0; }
void pb_sleep_ms(int milliseconds) { }
int pb_get_data(int points, int *real, int *imag) {
    for (int i = 0; i < points; ++i) { real[i] = i; imag[i] = -i; }
    return 0;
}
int pb_adc_zero(int set) { ++calls[7]; offset = set ? 42 : 0; return offset; }
