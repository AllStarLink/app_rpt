/*
 * LD_PRELOAD shim that mocks the USB radio device API used by chan_simpleusb.
 *
 * The state file selected by SIMPLEUSB_MOCK_STATE contains "1" when the
 * mocked USB device is connected and "0" when it is disconnected.
 */
#include <fcntl.h>
#include <signal.h>
#include <stddef.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

struct libusb_device;
struct libusb_device_handle;
typedef int PaError;
typedef void PaStream;

enum ast_radio_device_result {
	AST_RADIO_DEVICE_READY = 0,
	AST_RADIO_DEVICE_WAIT,
	AST_RADIO_DEVICE_CONFLICT,
	AST_RADIO_DEVICE_INVALID_CONFIG,
	AST_RADIO_DEVICE_ERROR,
};

enum ast_radio_mixer_capability {
	AST_RADIO_MIXER_CAPTURE_VOLUME = 1U << 0,
	AST_RADIO_MIXER_CAPTURE_SWITCH = 1U << 1,
	AST_RADIO_MIXER_PLAYBACK_VOLUME = 1U << 2,
	AST_RADIO_MIXER_PLAYBACK_SWITCH = 1U << 3,
};

struct ast_radio_device_request {
	const char *devstr;
	const char *serial;
	const char *owner;
	unsigned int required_caps;
	unsigned int minimum_input_channels;
	unsigned int minimum_output_channels;
};

struct ast_radio_mixer_element {
	const char *name;
	unsigned int index;
	unsigned int capabilities;
	long capture_min;
	long capture_max;
	long playback_min;
	long playback_max;
};

struct ast_radio_mixer_path {
	unsigned int element;
	int channel;
};

struct ast_radio_device {
	const char *devstr;
	const char *serial;
	unsigned short vendor_id;
	unsigned short product_id;
	unsigned int capabilities;
	int alsa_card;
	int alsa_capture_device;
	int alsa_playback_device;
	const char *alsa_capture_name;
	const char *alsa_playback_name;
	struct ast_radio_mixer_element *mixer_elements;
	size_t mixer_element_count;
	struct ast_radio_mixer_path *mixer_rx_paths;
	size_t mixer_rx_path_count;
	struct ast_radio_mixer_path *mixer_tx_paths;
	size_t mixer_tx_path_count;
	struct ast_radio_mixer_path *mixer_sidetone_paths;
	size_t mixer_sidetone_path_count;
	struct ast_radio_mixer_path *mixer_rx_boost_paths;
	size_t mixer_rx_boost_path_count;
	struct libusb_device *usb_device;
	unsigned int usb_bus;
	unsigned int usb_address;
	int pa_input_device;
	int pa_output_device;
	unsigned int pa_input_channels;
	unsigned int pa_output_channels;
	void *private_data;
};

struct ast_radio_pa_stream {
	PaStream *stream;
	int active;
	unsigned int input_channels;
	unsigned int output_channels;
};

static struct ast_radio_device mock_device;
static int mock_initialized;
static int mock_acquired;

static int mock_present(void)
{
	const char *path = getenv("SIMPLEUSB_MOCK_STATE");
	char state = '0';
	int fd;

	if (!path) {
		return 0;
	}
	fd = open(path, O_RDONLY);
	if (fd >= 0) {
		ssize_t result = read(fd, &state, 1);
		(void) result;
		close(fd);
	}
	return state == '1';
}

static void mock_init_device(void)
{
	if (mock_initialized) {
		return;
	}
	memset(&mock_device, 0, sizeof(mock_device));
	mock_device.devstr = "1-1.2:1.0";
	mock_device.serial = "TEST0001";
	mock_device.vendor_id = 0x0d8c;
	mock_device.product_id = 0x000c;
	mock_device.capabilities = 1U << 0;
	mock_device.alsa_card = 0;
	mock_device.alsa_capture_device = 0;
	mock_device.alsa_playback_device = 0;
	mock_device.alsa_capture_name = "mock capture";
	mock_device.alsa_playback_name = "mock playback";
	mock_device.usb_device = (struct libusb_device *) &mock_device;
	mock_device.usb_bus = 1;
	mock_device.usb_address = 2;
	mock_device.pa_input_device = 0;
	mock_device.pa_output_device = 0;
	mock_device.pa_input_channels = 1;
	mock_device.pa_output_channels = 2;
	mock_initialized = 1;
}

enum ast_radio_device_result ast_radio_device_acquire(const struct ast_radio_device_request *request, struct ast_radio_device **device)
{
	mock_init_device();
	if (!device) {
		return AST_RADIO_DEVICE_ERROR;
	}
	*device = NULL;
	if (!mock_present()) {
		return AST_RADIO_DEVICE_WAIT;
	}
	if (request) {
		if (request->serial && request->serial[0] && strcmp(request->serial, mock_device.serial) != 0) {
			return AST_RADIO_DEVICE_WAIT;
		}
		if (request->devstr && request->devstr[0] && strcmp(request->devstr, mock_device.devstr) != 0) {
			return AST_RADIO_DEVICE_WAIT;
		}
	}
	if (mock_acquired) {
		return AST_RADIO_DEVICE_CONFLICT;
	}
	mock_acquired = 1;
	*device = &mock_device;
	return AST_RADIO_DEVICE_READY;
}

unsigned int ast_radio_device_automatic_count(void)
{
	return 0;
}

int ast_radio_device_swap(struct ast_radio_device **first, struct ast_radio_device **second)
{
	(void) first;
	(void) second;
	return -1;
}

void ast_radio_device_release(struct ast_radio_device *device)
{
	if (device == &mock_device) {
		mock_acquired = 0;
	}
}

const char *ast_radio_device_result_str(enum ast_radio_device_result result)
{
	switch (result) {
	case AST_RADIO_DEVICE_READY:
		return "USB radio device is ready";
	case AST_RADIO_DEVICE_WAIT:
		return "No matching USB radio device is currently available";
	case AST_RADIO_DEVICE_CONFLICT:
		return "The selected USB radio device is already in use";
	case AST_RADIO_DEVICE_INVALID_CONFIG:
		return "The configured USB radio device selector is invalid";
	case AST_RADIO_DEVICE_ERROR:
		return "USB radio device discovery failed";
	default:
		return "Unknown USB radio device result";
	}
}

const struct ast_radio_mixer_element *ast_radio_device_mixer_element(const struct ast_radio_device *device,
	const struct ast_radio_mixer_path *path)
{
	(void) device;
	(void) path;
	return NULL;
}

long ast_radio_device_mixer_max(const struct ast_radio_device *device, const struct ast_radio_mixer_path *path, unsigned int capability)
{
	(void) device;
	(void) path;
	(void) capability;
	return 0;
}

long ast_radio_device_mixer_scale(const struct ast_radio_device *device, const struct ast_radio_mixer_path *path,
	unsigned int capability, int setting)
{
	(void) device;
	(void) path;
	(void) capability;
	return setting;
}

int ast_radio_device_set_mixer(const struct ast_radio_device *device, const struct ast_radio_mixer_path *path, unsigned int capability, long value)
{
	(void) device;
	(void) path;
	(void) capability;
	(void) value;
	return 0;
}

int ast_radio_device_set_mixer_paths(const struct ast_radio_device *device, const struct ast_radio_mixer_path *paths,
	size_t path_count, unsigned int capability, long value)
{
	(void) device;
	(void) paths;
	(void) path_count;
	(void) capability;
	(void) value;
	return 0;
}

int ast_radio_hid_set_outputs(struct libusb_device_handle *handle, unsigned char *outputs)
{
	(void) handle;
	(void) outputs;
	return mock_present() ? 4 : -1;
}

int ast_radio_hid_get_inputs(struct libusb_device_handle *handle, unsigned char *inputs)
{
	(void) handle;
	if (!mock_present()) {
		return -1;
	}
	if (inputs) {
		memset(inputs, 0xff, 4);
	}
	return 4;
}

unsigned short ast_radio_get_eeprom(struct libusb_device_handle *handle, unsigned short *buf)
{
	(void) handle;
	(void) buf;
	return 1;
}

void ast_radio_put_eeprom(struct libusb_device_handle *handle, unsigned short *buf)
{
	(void) handle;
	(void) buf;
}

PaError ast_radio_pa_open_device(struct ast_radio_pa_stream *ps, const struct ast_radio_device *device)
{
	if (!ps || !device || !mock_present()) {
		return -1;
	}
	ps->output_channels = 2;
	ps->stream = (PaStream *) &mock_device;
	ps->active = 0;
	return 0;
}

PaError ast_radio_pa_start(struct ast_radio_pa_stream *ps)
{
	if (!ps || !ps->stream || !mock_present()) {
		return -1;
	}
	ps->active = 1;
	return 0;
}

void ast_radio_pa_stop(struct ast_radio_pa_stream *ps)
{
	if (!ps) {
		return;
	}
	ps->stream = NULL;
	ps->active = 0;
}

PaError ast_radio_pa_read(struct ast_radio_pa_stream *ps, short *buf, unsigned long frames, int timeout_ms, volatile sig_atomic_t *stop)
{
	(void) timeout_ms;
	if (!ps || !ps->stream || !buf) {
		return -1;
	}
	if (!mock_present()) {
		return -1;
	}
	usleep(20000);
	if (stop && *stop) {
		/* PortAudio paTimedOut makes the audio thread exit its loop. */
		return -9987;
	}
	memset(buf, 0, frames * sizeof(short));
	return 0;
}

PaError ast_radio_pa_write(struct ast_radio_pa_stream *ps, const short *data, unsigned long frames)
{
	(void) ps;
	(void) data;
	(void) frames;
	return mock_present() ? 0 : -1;
}

long ast_radio_pa_write_available(struct ast_radio_pa_stream *ps)
{
	(void) ps;
	return 4800;
}

int libusb_open(struct libusb_device *dev, struct libusb_device_handle **handle)
{
	if (!dev || !handle || !mock_present()) {
		return -4;
	}
	*handle = (struct libusb_device_handle *) &mock_device;
	return 0;
}

int libusb_claim_interface(struct libusb_device_handle *dev_handle, int interface_number)
{
	(void) dev_handle;
	(void) interface_number;
	return mock_present() ? 0 : -4;
}

int libusb_detach_kernel_driver(struct libusb_device_handle *dev_handle, int interface_number)
{
	(void) dev_handle;
	(void) interface_number;
	return mock_present() ? 0 : -4;
}

void libusb_close(struct libusb_device_handle *dev_handle)
{
	(void) dev_handle;
}
