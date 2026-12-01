/* USB implementation of the existing FLInst SWIG interface. */
#include <Python.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <time.h>
#include "spinapi.h"
#include "caps.h"
#include "driver-usb.h"
#include "usb.h"
#include "spincore_config.h"

extern BOARD_INFO board[];
extern int cur_board;
static int initialized;
static int configured_points;
static int configured_total;
static int programming;
static int phase_count;
static int instructions;
static int jump_addresses[10];

/* SINGLE_USE_EXCEPTION -- SWIG-exported cleanup registered with atexit. */
void _shutdown(void)
{
    if (initialized) {
        pb_stop();
        pb_close();
    } else {
        os_usb_close();
    }
    initialized = programming = configured_points = configured_total = 0;
    flinst_usb_failed = 0;
}

static int checked(int result, const char *operation)
{
    if (result < 0 || flinst_usb_failed) {
        if (!PyErr_Occurred())
            PyErr_Format(PyExc_RuntimeError, "SpinCore USB %s failed: %s",
                         operation, flinst_usb_failed ?
                         "USB transfer failed or returned incomplete data" :
                         pb_get_error());
        _shutdown();
        return -1;
    }
    return result;
}
#define CHECK(operation) \
    do { if (checked((operation), #operation) < 0) return -1; } while (0)

static int ensure_board(void)
{
    if (initialized) return 0;
    flinst_usb_failed = 0;
    int count = pb_count_boards();
    if (count <= FLINST_BOARD_INDEX) {
        PyErr_Format(PyExc_RuntimeError,
            "SpinCore USB board index %d unavailable (%d boards found)",
            FLINST_BOARD_INDEX, count);
        return -1;
    }
    CHECK(pb_select_board(FLINST_BOARD_INDEX));
    CHECK(pb_init());
    initialized = 1;
    if (!board[cur_board].is_usb || board[cur_board].is_radioprocessor != 1
        || board[cur_board].acquisition_disabled
        || board[cur_board].firmware_id == 0x0c12
        || !board[cur_board].supports_scan_segments
        || !board[cur_board].supports_dds_shape) {
        PyErr_Format(PyExc_RuntimeError,
            "Unsupported USB RadioProcessor capabilities (firmware 0x%04x)",
            board[cur_board].firmware_id);
        _shutdown();
        return -1;
    }
    /* Vendor RadioProcessor examples use the ADC/core clock, not 50 MHz. */
    pb_core_clock(75.0);
    CHECK(pb_set_defaults());
    return 0;
}

static int idle(void)
{
    CHECK(ensure_board());
    int status = checked(pb_read_status(), "read status");
    if (status < 0) return -1;
    if (status & (4 | 8 | 16)) {
        PyErr_SetString(PyExc_RuntimeError,
                       "Stop the USB board before reconfiguring it");
        return -1;
    }
    return 0;
}

char *get_time(void)
{
    time_t now = time(NULL);
    return ctime(&now);
}

void flinst_pause(void)
{
    PyErr_SetString(PyExc_RuntimeError,
        "USB operations do not prompt on stdin; use stopBoard() to stop tuning");
}

int configureTX(int adcOffset, double carrierFreq_MHz, double *tx_phases,
                int nPhases, double amplitude, unsigned int nPoints)
{
    /* SWIG accepts only None for adcOffset on this backend. */
    if (!isfinite(carrierFreq_MHz) || carrierFreq_MHz < 0
        || carrierFreq_MHz > 100 || !isfinite(amplitude)
        || amplitude < 0 || amplitude > 1 || nPoints == 0 || nPhases < 1) {
        PyErr_SetString(PyExc_ValueError, "Invalid USB transmitter parameters");
        return -1;
    }
    for (int i = 0; i < nPhases; ++i) {
        if (!isfinite(tx_phases[i])) {
            PyErr_SetString(PyExc_ValueError, "TX phases must be finite");
            return -1;
        }
    }
    CHECK(idle());
    if (nPoints > board[cur_board].num_points
        || nPhases > board[cur_board].num_phase2) {
        PyErr_SetString(PyExc_ValueError,
                       "USB point count or TX phase count exceeds board limits");
        return -1;
    }
    CHECK(pb_start_programming(FREQ_REGS));
    CHECK(pb_set_freq(carrierFreq_MHz));
    CHECK(pb_stop_programming());
    CHECK(pb_start_programming(TX_PHASE_REGS));
    for (int i = 0; i < nPhases; ++i) CHECK(pb_set_phase(tx_phases[i]));
    CHECK(pb_stop_programming());
    /* Match the quadrature convention in the vendor singlepulse example. */
    CHECK(pb_start_programming(COS_PHASE_REGS));
    CHECK(pb_set_phase(90.0));
    CHECK(pb_stop_programming());
    CHECK(pb_start_programming(SIN_PHASE_REGS));
    CHECK(pb_set_phase(0.0));
    CHECK(pb_stop_programming());
    CHECK(pb_set_amp((float)amplitude, 0));
    CHECK(pb_set_num_points(nPoints));
    instructions = programming = 0;
    phase_count = nPhases;
    configured_points = nPoints;
    configured_total = 0;
    return 0;
}

double configureRX(double SW_kHz, unsigned int nPoints, unsigned int nScans,
                   unsigned int nEchoes, unsigned int nPhaseSteps)
{
    if (!isfinite(SW_kHz) || SW_kHz <= 0 || !nPoints || !nScans
        || nScans > INT_MAX || !nEchoes || !nPhaseSteps) {
        PyErr_SetString(PyExc_ValueError, "Invalid USB acquisition parameters");
        return -1;
    }
    CHECK(idle());
    uint64_t segments = (uint64_t)nEchoes * nPhaseSteps;
    if (segments > 65535 || nPoints != configured_points
        || segments * nPoints > board[cur_board].num_points) {
        PyErr_SetString(PyExc_ValueError,
            "USB acquisition size exceeds capacity or disagrees with configureTX");
        return -1;
    }
    double decimation = floor(75000.0 / SW_kHz / 8.0 + 0.5);
    if (decimation < 70) decimation = 70;
    if (decimation > board[cur_board].cic_max_decim
        || fabs(75000.0 / (8 * decimation) - SW_kHz) > 0.001) {
        PyErr_SetString(PyExc_ValueError,
            "Use get_integer_sampling_intervals() for USB spectral width");
        return -1;
    }
    int actual_decimation = checked(
        pb_setup_filters(SW_kHz / 1000.0, nScans, 0), "configure filters");
    if (actual_decimation <= 0) return -1;
    if (actual_decimation != (int)(8 * decimation)) {
        PyErr_SetString(PyExc_RuntimeError,
                       "USB filter decimation disagrees with sampling grid");
        return -1;
    }
    CHECK(pb_set_scan_segments((int)segments));
    CHECK(pb_scan_count(1));
    configured_total = (int)(segments * nPoints);
    return nPoints * actual_decimation / 75000.0;
}

static int instruction(int phase, int tx, int reset, int acquire, int flags,
                       int opcode, int data, double length_ns)
{
    if (!isfinite(length_ns) || length_ns * 0.075 < 5
        || length_ns * 0.075 > UINT32_MAX) {
        PyErr_SetString(PyExc_ValueError, "USB instruction duration out of range");
        return -1;
    }
    if (instructions >= board[cur_board].num_instructions) {
        PyErr_SetString(PyExc_ValueError, "USB pulse program exceeds memory");
        return -1;
    }
    int address = checked(pb_inst_radio_shape(
        0, 0, 0, phase, tx, reset, acquire, 0, 0, flags, opcode, data,
        length_ns), "program instruction");
    if (address >= 0) ++instructions;
    return address;
}

int init_ppg(void)
{
    CHECK(idle());
    if (!configured_points) {
        PyErr_SetString(PyExc_RuntimeError, "Call configureTX before init_ppg");
        return -1;
    }
    CHECK(pb_start_programming(PULSE_PROGRAM));
    for (int i = 0; i < 10; ++i) jump_addresses[i] = -1;
    instructions = 0;
    programming = 1;
    return 0;
}

int ppg_element(char *label, double firstarg, int secondarg)
{
    if (!programming) {
        PyErr_SetString(PyExc_RuntimeError, "Call init_ppg before programming");
        return -1;
    }
    if (!strcmp(label, "pulse") || !strcmp(label, "pulse_TTL")) {
        if (secondarg < 0 || secondarg >= phase_count) goto invalid;
        CHECK(instruction(secondarg, 1, 0, 0, !strcmp(label, "pulse_TTL"),
                          CONTINUE, 0, firstarg * 1000));
    } else if (!strcmp(label, "marker") || !strcmp(label, "jumpto")) {
        if (!isfinite(firstarg) || firstarg < 0 || firstarg >= 10
            || floor(firstarg) != firstarg) goto invalid;
        int index = (int)firstarg;
        if (!strcmp(label, "marker")) {
            if (secondarg < 1 || secondarg > 1048576) goto invalid;
            jump_addresses[index] = instruction(0, 0, 0, 0, 0, LOOP,
                                                 secondarg, 1000);
            if (jump_addresses[index] < 0) return -1;
        } else {
            if (secondarg || jump_addresses[index] < 0) goto invalid;
            CHECK(instruction(0, 0, 0, 0, 0, END_LOOP,
                              jump_addresses[index], 1000));
        }
    } else {
        if (secondarg) goto invalid;
        if (!strcmp(label, "phase_reset")) {
            CHECK(instruction(0, 0, 1, 0, 0, CONTINUE, 0, firstarg * 1000));
            CHECK(instruction(0, 0, 0, 0, 0, CONTINUE, 0, 1000));
        } else if (!strcmp(label, "acquire")) {
            if (!configured_total) goto invalid;
            CHECK(instruction(0, 0, 0, 1, 0, CONTINUE, 0, firstarg * 1e6));
        } else if (!strcmp(label, "delay") || !strcmp(label, "delay_TTL")) {
            CHECK(instruction(0, 0, 0, 0, !strcmp(label, "delay_TTL"),
                              CONTINUE, 0, firstarg * 1000));
        } else goto invalid;
    }
    return 0;
invalid:
    PyErr_Format(PyExc_ValueError, "Invalid USB pulse element: %s", label);
    return -1;
}

char *exception_info(void) { return "Invalid USB pulse element"; }

int stop_ppg(void)
{
    if (!programming) {
        PyErr_SetString(PyExc_RuntimeError, "No USB program is being written");
        return -1;
    }
    CHECK(instruction(0, 0, 0, 0, 0, STOP, 0, 1000));
    CHECK(pb_stop_programming());
    programming = 0;
    return 0;
}

int runBoard(void)
{
    if (!initialized || programming || !instructions) {
        PyErr_SetString(PyExc_RuntimeError, "Finish the USB pulse program first");
        return -1;
    }
    CHECK(pb_start());
    for (;;) {
        int status = checked(pb_read_status(), "read status");
        if (status < 0) return -1;
        if ((status & 1) && !(status & (4 | 16))) return 0;
        if (PyErr_CheckSignals() < 0) {
            _shutdown();
            return -1;
        }
        Py_BEGIN_ALLOW_THREADS
        pb_sleep_ms(1);
        Py_END_ALLOW_THREADS
    }
}

void stopBoard(void)
{
    if (initialized) checked(pb_stop(), "stop");
}

void getData(int *output_array, int length, unsigned int nPoints,
             unsigned int nEchoes, unsigned int nPhaseSteps)
{
    uint64_t segments = (uint64_t)nEchoes * nPhaseSteps;
    if (!initialized || !nPoints || segments > 65535
        || segments * nPoints != configured_total
        || length != 2 * configured_total || !configured_total) {
        PyErr_SetString(PyExc_ValueError, "USB data length disagrees with acquisition");
        return;
    }
    int status = checked(pb_read_status(), "read status before acquisition data");
    if (status < 0) return;
    if (status & (4 | 8 | 16)) {
        PyErr_SetString(PyExc_RuntimeError, "USB acquisition is not finished");
        return;
    }
    int *real = PyMem_Malloc(configured_total * sizeof(int));
    int *imag = PyMem_Malloc(configured_total * sizeof(int));
    if (!real || !imag) {
        PyMem_Free(real);
        PyMem_Free(imag);
        PyErr_NoMemory();
        return;
    }
    if (checked(pb_get_data(configured_total, real, imag), "read acquisition") >= 0) {
        for (int i = 0; i < configured_total; ++i) {
            output_array[2 * i] = real[i];
            output_array[2 * i + 1] = imag[i];
        }
    }
    PyMem_Free(real);
    PyMem_Free(imag);
}

int adc_offset(void)
{
    CHECK(idle());
    return checked(pb_adc_zero(1), "latch ADC offset");
}

void tune(double carrier_freq)
{
    double phase = 0;
    if (configureTX(0, carrier_freq, &phase, 1, 1, 1) < 0
        || init_ppg() < 0) return;
    int address = instruction(0, 1, 0, 0, 0, CONTINUE, 0, 4000);
    if (address < 0
        || instruction(0, 0, 0, 0, 0, BRANCH, address, 5e6) < 0
        || checked(pb_stop_programming(), "finish tuning program") < 0) return;
    programming = 0;
    checked(pb_start(), "start tuning (stop with stopBoard)");
}
