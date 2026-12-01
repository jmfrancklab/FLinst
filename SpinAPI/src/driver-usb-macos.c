/* FLInst adaptation of Tom Pratum's driver_usb_osx.c (2007-2011).
 * Uses the IOKit interface from that SpinAPI Mac port, with read-only
 * enumeration, selected-device opening and synchronous bounded transfers.
 * Original source: spincore.com/CD/Setup/OSX/spinapi_osx_lib0111.tar.gz
 * See License.txt. This is an altered source, not an official SpinCore build.
 */
#include <CoreFoundation/CoreFoundation.h>
#include <IOKit/IOCFPlugIn.h>
#include <IOKit/IOKitLib.h>
#include <IOKit/usb/IOUSBLib.h>
#include <stdint.h>
#include <stdlib.h>
#include "driver-usb.h"
#include "usb.h"

static io_service_t devices[128];
static UInt32 locations[128];
static int device_count;
static int opened_device = -1;
static IOUSBDeviceInterface **device;
static IOUSBInterfaceInterface300 **interface;
static UInt8 pipes[256];
int pid_list[128];

int os_usb_close(void)
{
    if (interface) {
        (*interface)->USBInterfaceClose(interface);
        (*interface)->Release(interface);
        interface = NULL;
    }
    if (device) {
        (*device)->USBDeviceClose(device);
        (*device)->Release(device);
        device = NULL;
    }
    opened_device = -1;
    for (int i = 0; i < device_count; ++i) IOObjectRelease(devices[i]);
    device_count = 0;
    return 0;
}

int os_usb_count_devices(int vendor_id)
{
    io_iterator_t iterator = 0;
    io_service_t service;
    if (opened_device >= 0) return device_count;
    for (int i = 0; i < device_count; ++i) IOObjectRelease(devices[i]);
    device_count = 0;
    CFMutableDictionaryRef matching = IOServiceMatching(kIOUSBDeviceClassName);
    if (!matching) return -1;
    int vendor = 0x0403, product = 0xc1a9;
    CFNumberRef value = CFNumberCreate(NULL, kCFNumberIntType, &vendor);
    CFDictionarySetValue(matching, CFSTR(kUSBVendorID), value);
    CFRelease(value);
    value = CFNumberCreate(NULL, kCFNumberIntType, &product);
    CFDictionarySetValue(matching, CFSTR(kUSBProductID), value);
    CFRelease(value);
    if (IOServiceGetMatchingServices(kIOMainPortDefault, matching, &iterator))
        return -1;
    while ((service = IOIteratorNext(iterator))) {
        if (device_count == 128) {
            IOObjectRelease(service);
            continue;
        }
        UInt32 location = 0;
        value = IORegistryEntryCreateCFProperty(
            service, CFSTR(kUSBDevicePropertyLocationID), NULL, 0);
        if (value) {
            CFNumberGetValue(value, kCFNumberSInt32Type, &location);
            CFRelease(value);
        }
        int position = device_count++;
        while (position && locations[position - 1] > location) {
            locations[position] = locations[position - 1];
            devices[position] = devices[position - 1];
            --position;
        }
        devices[position] = service;
        locations[position] = location;
    }
    IOObjectRelease(iterator);
    for (int i = 0; i < device_count; ++i) pid_list[i] = product;
    return device_count;
}

int os_usb_init(int dev_num)
{
    IOCFPlugInInterface **plugin = NULL;
    SInt32 score;
    io_iterator_t iterator = 0;
    io_service_t service;
    if (dev_num < 0 || dev_num >= device_count || opened_device >= 0)
        return -1;
    if (IOCreatePlugInInterfaceForService(devices[dev_num],
            kIOUSBDeviceUserClientTypeID, kIOCFPlugInInterfaceID,
            &plugin, &score)) return -1;
    HRESULT result = (*plugin)->QueryInterface(plugin,
        CFUUIDGetUUIDBytes(kIOUSBDeviceInterfaceID), (LPVOID *)&device);
    IODestroyPlugInInterface(plugin);
    if (result || !device) return -1;
    if ((*device)->USBDeviceOpen(device)) goto fail;
    UInt8 configuration;
    if ((*device)->GetConfiguration(device, &configuration)) goto fail;
    if (!configuration) {
        IOUSBConfigurationDescriptorPtr descriptor;
        if ((*device)->GetConfigurationDescriptorPtr(device, 0, &descriptor)
            || (*device)->SetConfiguration(device,
                                            descriptor->bConfigurationValue))
            goto fail;
    }
    IOUSBFindInterfaceRequest request = {
        kIOUSBFindInterfaceDontCare, kIOUSBFindInterfaceDontCare,
        kIOUSBFindInterfaceDontCare, kIOUSBFindInterfaceDontCare
    };
    if ((*device)->CreateInterfaceIterator(device, &request, &iterator))
        goto fail;
    while ((service = IOIteratorNext(iterator))) {
        result = IOCreatePlugInInterfaceForService(service,
            kIOUSBInterfaceUserClientTypeID, kIOCFPlugInInterfaceID,
            &plugin, &score);
        IOObjectRelease(service);
        if (result) continue;
        result = (*plugin)->QueryInterface(plugin,
            CFUUIDGetUUIDBytes(kIOUSBInterfaceInterfaceID300),
            (LPVOID *)&interface);
        IODestroyPlugInInterface(plugin);
        if (result || !interface) continue;
        if ((*interface)->USBInterfaceOpen(interface)) {
            (*interface)->Release(interface);
            interface = NULL;
            continue;
        }
        UInt8 endpoints;
        for (int i = 0; i < 256; ++i) pipes[i] = 0;
        if (!(*interface)->GetNumEndpoints(interface, &endpoints)) {
            for (UInt8 pipe = 1; pipe <= endpoints; ++pipe) {
                UInt8 direction, number, type, interval;
                UInt16 packet_size;
                if (!(*interface)->GetPipeProperties(interface, pipe,
                        &direction, &number, &type, &packet_size, &interval))
                    pipes[number | (direction == kUSBIn ? 0x80 : 0)] = pipe;
            }
        }
        if (pipes[0x01] && pipes[0x02] && pipes[0x86]) {
            opened_device = dev_num;
            IOObjectRelease(iterator);
            return 0xc1a9;
        }
        (*interface)->USBInterfaceClose(interface);
        (*interface)->Release(interface);
        interface = NULL;
    }
fail:
    if (iterator) IOObjectRelease(iterator);
    os_usb_close();
    flinst_usb_failed = 1;
    return -1;
}

int os_usb_write(int dev_num, int endpoint, const void *data, int size)
{
    if (flinst_usb_failed || !interface || dev_num != opened_device
        || endpoint < 0 || endpoint > 255 || !pipes[endpoint] || size < 0
        || (*interface)->WritePipeTO(interface, pipes[endpoint],
                                    (void *)data, size, 1000, 1000)) {
        flinst_usb_failed = 1;
        return -1;
    }
    return size;
}

int os_usb_read(int dev_num, int endpoint, void *data, int size)
{
    UInt32 received = size;
    if (flinst_usb_failed || !interface || dev_num != opened_device
        || endpoint < 0 || endpoint > 255 || !pipes[endpoint] || size < 0
        || (*interface)->ReadPipeTO(interface, pipes[endpoint], data,
                                   &received, 1000, 1000)
        || received != (UInt32)size) {
        flinst_usb_failed = 1;
        return -1;
    }
    return received;
}

int os_usb_reset_pipes(int dev_num)
{
    if (!interface || dev_num != opened_device) return -1;
    for (int endpoint = 0; endpoint < 256; ++endpoint) {
        if (pipes[endpoint]
            && (*interface)->ClearPipeStallBothEnds(interface, pipes[endpoint])) {
            flinst_usb_failed = 1;
            return -1;
        }
    }
    return 0;
}
