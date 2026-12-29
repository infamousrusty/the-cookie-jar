/*
 * A stand-in for libusb-1.0, with RTL2832U sticks that have an R820T tuner.
 *
 * The real librtlsdr and the real SoapySDR module run on top of it, so what is tested
 * is their behaviour and not what we believe of it. Whatever they write into the
 * registers of the tuner and of the demodulator is worked out again as a frequency, a
 * gain and a rate, and the samples are made to match.
 *
 * The sticks are folders in $STAND_IN/sys/bus/usb/devices, with the files that Linux
 * has there, and these besides:
 *
 *   signals      lines with a frequency in hertz and a level in dBFS at 0 dB of gain
 *   keyed        "hertz level steps/s" of one more signal, and in the line below it the
 *                carrier step by step, 1 for on and 0 for off, again and again
 *   crystal_ppm  how far the crystal is off
 *   fault        one word, read again all the time:
 *                no_permission, television (another driver has it, and lets go),
 *                stuck (that driver does not let go), unlocked (no lock above 1 GHz),
 *                deaf (commands fail), silent (no samples come, and nobody says so),
 *                errors (every transfer fails), crash, hang
 *
 * A folder that disappears is a stick that was pulled out.
 */
#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <libusb.h>
#include <math.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <time.h>
#include <unistd.h>

#define MOST_DEVICES 16
#define MOST_SIGNALS 16
#define CHANGES 64
#define CRYSTAL 28800000.0
#define TUNER 0x34

struct libusb_context {
	int unused;
};

struct libusb_device {
	int references;
	char folder[600];
	int bus, address;
};

/* What was set from this sample on. */
struct change {
	long long from;
	double centre, gain;
};

struct libusb_device_handle {
	struct libusb_device *device;
	int file;
	bool detached;
	unsigned char demodulator[16][256];
	unsigned char system[8][65536];
	unsigned char tuner[256];
	unsigned char pointer;
	/* the stream */
	double start, rate, crystal;
	long long given;
	struct change changes[CHANGES];
	int count;
	double signal_hz[MOST_SIGNALS], signal_level[MOST_SIGNALS];
	int signals;
	double keyed_hz, keyed_level, keyed_rate;
	char *steps;
	size_t step_count;
	int transfers;
};

struct waiting {
	struct libusb_transfer *transfer;
	bool cancelled;
	struct waiting *next;
};

static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static struct waiting *first;

static double now(void)
{
	struct timespec t;
	clock_gettime(CLOCK_MONOTONIC, &t);
	return t.tv_sec + t.tv_nsec * 1e-9;
}

static const char *root(void)
{
	const char *folder = getenv("STAND_IN");
	return folder ? folder : "/nonexistent";
}

/* The first line of a file of the stick, without its end. */
static bool text(const struct libusb_device *device, const char *name, char *into, size_t size)
{
	char path[700];
	snprintf(path, sizeof path, "%s/%s", device->folder, name);
	into[0] = 0;
	FILE *file = fopen(path, "re");
	if (!file)
		return false;
	if (!fgets(into, size, file))
		into[0] = 0;
	into[strcspn(into, "\n")] = 0;
	fclose(file);
	return true;
}

static bool there(const struct libusb_device *device)
{
	return access(device->folder, F_OK) == 0;
}

static bool fault(const struct libusb_device *device, const char *name)
{
	char word[40];
	return text(device, "fault", word, sizeof word) && !strcmp(word, name);
}

/* --- devices --- */

int libusb_init(libusb_context **context)
{
	*context = calloc(1, sizeof **context);
	return 0;
}

void libusb_exit(libusb_context *context)
{
	free(context);
}

static int backwards(const struct dirent **a, const struct dirent **b)
{
	return strcmp((*b)->d_name, (*a)->d_name);
}

ssize_t libusb_get_device_list(libusb_context *context, libusb_device ***list)
{
	char path[256], word[40];
	struct dirent **names;
	ssize_t count = 0;

	(void)context;
	*list = calloc(MOST_DEVICES + 1, sizeof **list);
	snprintf(path, sizeof path, "%s/sys/bus/usb/devices", root());
	int found = scandir(path, &names, NULL, backwards);
	for (int i = 0; i < found; i++) {
		struct libusb_device device = {.references = 1};
		snprintf(device.folder, sizeof device.folder, "%s/%s", path, names[i]->d_name);
		if (names[i]->d_name[0] != '.' && count < MOST_DEVICES &&
		    text(&device, "idVendor", word, sizeof word)) {
			text(&device, "busnum", word, sizeof word);
			device.bus = atoi(word);
			text(&device, "devnum", word, sizeof word);
			device.address = atoi(word);
			(*list)[count] = malloc(sizeof device);
			*(*list)[count++] = device;
		}
		free(names[i]);
	}
	if (found >= 0)
		free(names);
	return count;
}

static void let_go(struct libusb_device *device)
{
	if (--device->references == 0)
		free(device);
}

void libusb_free_device_list(libusb_device **list, int unreference)
{
	for (int i = 0; unreference && list[i]; i++)
		let_go(list[i]);
	free(list);
}

uint8_t libusb_get_bus_number(libusb_device *device)
{
	return device->bus;
}

uint8_t libusb_get_device_address(libusb_device *device)
{
	return device->address;
}

int libusb_get_device_descriptor(libusb_device *device, struct libusb_device_descriptor *into)
{
	char word[40];
	memset(into, 0, sizeof *into);
	text(device, "idVendor", word, sizeof word);
	into->idVendor = strtol(word, NULL, 16);
	text(device, "idProduct", word, sizeof word);
	into->idProduct = strtol(word, NULL, 16);
	into->iManufacturer = 1;
	into->iProduct = 2;
	into->iSerialNumber = 3;
	return 0;
}

/* A signal that goes on and off, if the stick has one. */
static void keyed(libusb_device_handle *handle)
{
	char path[700];
	size_t room = 0;
	snprintf(path, sizeof path, "%s/keyed", handle->device->folder);
	FILE *file = fopen(path, "re");
	if (!file)
		return;
	double level;
	if (fscanf(file, "%lf %lf %lf ", &handle->keyed_hz, &level, &handle->keyed_rate) == 3 &&
	    getline(&handle->steps, &room, file) > 0) {
		handle->keyed_level = pow(10, level / 20);
		handle->step_count = strspn(handle->steps, "01");
	}
	fclose(file);
}

int libusb_open(libusb_device *device, libusb_device_handle **into)
{
	char path[700], line[80];

	if (!there(device))
		return LIBUSB_ERROR_NO_DEVICE;
	if (fault(device, "no_permission"))
		return LIBUSB_ERROR_ACCESS;
	snprintf(path, sizeof path, "%s/dev/bus/usb/%03d/%03d", root(), device->bus,
		 device->address);
	int file = open(path, O_RDWR | O_CLOEXEC);
	if (file < 0)
		return errno == EACCES ? LIBUSB_ERROR_ACCESS : LIBUSB_ERROR_NO_DEVICE;
	libusb_device_handle *handle = calloc(1, sizeof *handle);
	handle->device = device;
	handle->file = file;
	device->references++;
	text(device, "crystal_ppm", line, sizeof line);
	handle->crystal = CRYSTAL * (1 + atof(line) * 1e-6);
	snprintf(path, sizeof path, "%s/signals", device->folder);
	FILE *signals = fopen(path, "re");
	while (signals && handle->signals < MOST_SIGNALS && fgets(line, sizeof line, signals)) {
		double level;
		if (sscanf(line, "%lf %lf", &handle->signal_hz[handle->signals], &level) == 2)
			handle->signal_level[handle->signals++] = pow(10, level / 20);
	}
	if (signals)
		fclose(signals);
	keyed(handle);
	*into = handle;
	return 0;
}

void libusb_close(libusb_device_handle *handle)
{
	close(handle->file);
	let_go(handle->device);
	free(handle->steps);
	free(handle);
}

libusb_device *libusb_get_device(libusb_device_handle *handle)
{
	return handle->device;
}

int libusb_get_string_descriptor_ascii(libusb_device_handle *handle, uint8_t index,
				       unsigned char *data, int length)
{
	static const char *const names[] = {"", "manufacturer", "product", "serial"};
	char word[256];
	if (index < 1 || index > 3 || !text(handle->device, names[index], word, sizeof word))
		return LIBUSB_ERROR_NOT_FOUND;
	snprintf((char *)data, length, "%s", word);
	return strlen((char *)data);
}

int libusb_kernel_driver_active(libusb_device_handle *handle, int interface)
{
	(void)interface;
	return !handle->detached &&
	       (fault(handle->device, "television") || fault(handle->device, "stuck"));
}

int libusb_detach_kernel_driver(libusb_device_handle *handle, int interface)
{
	(void)interface;
	if (fault(handle->device, "stuck"))
		return LIBUSB_ERROR_OTHER;
	handle->detached = true;
	return 0;
}

int libusb_attach_kernel_driver(libusb_device_handle *handle, int interface)
{
	(void)interface;
	handle->detached = false;
	return 0;
}

int libusb_claim_interface(libusb_device_handle *handle, int interface)
{
	(void)interface;
	return flock(handle->file, LOCK_EX | LOCK_NB) ? LIBUSB_ERROR_BUSY : 0;
}

int libusb_release_interface(libusb_device_handle *handle, int interface)
{
	(void)interface;
	flock(handle->file, LOCK_UN);
	return 0;
}

int libusb_reset_device(libusb_device_handle *handle)
{
	(void)handle;
	return 0;
}

/* --- the chips --- */

static double tuned_to(const libusb_device_handle *handle)
{
	const unsigned char *r = handle->tuner, *d = handle->demodulator[1];
	int whole = 4 * (r[0x14] & 0x3f) + (r[0x14] >> 6) + 13;
	double oscillator = 2 * handle->crystal * (whole + (r[0x15] | r[0x16] << 8) / 65536.0) /
			    (2 << (r[0x10] >> 5));
	int between = (d[0x19] & 0x3f) << 16 | d[0x1a] << 8 | d[0x1b];
	if (between & 0x200000)
		between -= 0x400000;
	return oscillator + between * handle->crystal / (1 << 22);
}

static double amplified(const libusb_device_handle *handle)
{
	static const int low[] = {0, 9, 13, 40, 38, 13, 31, 22, 26, 31, 26, 14, 19, 5, 35, 13};
	static const int mixer[] = {0, 5, 10, 10, 19, 9, 10, 25, 17, 10, 8, 16, 13, 6, 3, -8};
	int tenths = 0;
	if (!(handle->tuner[0x05] & 0x10))
		return 10; /* its own choice */
	for (int i = 0; i <= (handle->tuner[0x05] & 0x0f); i++)
		tenths += low[i];
	for (int i = 0; i <= (handle->tuner[0x07] & 0x0f); i++)
		tenths += mixer[i];
	return pow(10, tenths / 200.0);
}

static double speed(const libusb_device_handle *handle)
{
	const unsigned char *d = handle->demodulator[1];
	unsigned int ratio = d[0x9f] << 24 | d[0xa0] << 16 | d[0xa1] << 8 | d[0xa2];
	int offset = (d[0x3e] & 0x3f) << 8 | d[0x3f];
	if (offset & 0x2000)
		offset -= 0x4000;
	ratio |= (ratio & 0x08000000) << 1;
	return ratio ? handle->crystal * (1 << 22) / ratio * (1 + offset / 16777216.0) : 0;
}

/* Remember from which sample on the registers say something else. */
static void notice(libusb_device_handle *handle)
{
	struct change next = {.centre = tuned_to(handle), .gain = amplified(handle)};
	double moment = now(), rate = speed(handle);
	struct change *last = &handle->changes[(handle->count + CHANGES - 1) % CHANGES];

	if (rate != handle->rate) {
		handle->rate = rate;
		handle->start = moment;
		handle->given = 0;
		handle->count = 0;
	}
	next.from = (moment - handle->start) * rate;
	if (handle->count && last->centre == next.centre && last->gain == next.gain)
		return;
	handle->changes[handle->count++ % CHANGES] = next;
}

static int registers(libusb_device_handle *handle, bool write, uint16_t value, uint16_t index,
		     unsigned char *data, uint16_t length)
{
	int block = (index & ~0x10) >> 8;

	if (block == 0 && (value & 0xff) == 0x20) { /* the demodulator, by pages */
		unsigned char *page = handle->demodulator[index & 0x0f];
		for (int i = 0; i < length; i++) {
			unsigned char *at = &page[(unsigned char)((value >> 8) + i)];
			write ? (*at = data[i]) : (data[i] = *at);
		}
	} else if (block == 6) { /* the bus to the tuner */
		if (value != TUNER)
			return LIBUSB_ERROR_PIPE;
		if (write) {
			handle->pointer = data[0];
			for (int i = 1; i < length; i++)
				handle->tuner[(unsigned char)(data[0] + i - 1)] = data[i];
		} else {
			/* It says who it is, whether it holds, and that its filter is fine.
			 * The bits come in the wrong order. */
			bool held = !fault(handle->device, "unlocked") || tuned_to(handle) < 1e9;
			unsigned char says[] = {0x69, 0x00, held ? 0x02 : 0x00, 0x00, 0x14};
			for (int i = 0; i < length; i++)
				data[i] = i < 5 ? says[i] : 0;
		}
	} else if (block < 8) {
		for (int i = 0; i < length; i++) {
			unsigned char *at = &handle->system[block][(uint16_t)(value + i)];
			write ? (*at = data[i]) : (data[i] = *at);
		}
	}
	if (write)
		notice(handle);
	return length;
}

int libusb_control_transfer(libusb_device_handle *handle, uint8_t type, uint8_t request,
			    uint16_t value, uint16_t index, unsigned char *data,
			    uint16_t length, unsigned int timeout)
{
	(void)request;
	(void)timeout;
	if (!there(handle->device))
		return LIBUSB_ERROR_NO_DEVICE;
	if (fault(handle->device, "deaf"))
		return LIBUSB_ERROR_IO;
	pthread_mutex_lock(&lock);
	int result = registers(handle, !(type & LIBUSB_ENDPOINT_IN), value, index, data, length);
	pthread_mutex_unlock(&lock);
	return result;
}

/* --- samples --- */

static unsigned char number(double part)
{
	double value = part * 127.5 + 127.5;
	return value < 0 ? 0 : value > 255 ? 255 : lrint(value);
}

static double noise(unsigned int *seed)
{
	double sum = 0;
	for (int i = 0; i < 4; i++)
		sum += rand_r(seed) / (double)RAND_MAX - 0.5;
	return sum * 0.0012; /* about -60 dBFS */
}

static void hear(libusb_device_handle *handle, unsigned char *into, int samples)
{
	unsigned int seed = handle->given;
	int entry = handle->count > CHANGES ? handle->count - CHANGES : 0;

	for (int i = 0; i < samples; i++, handle->given++) {
		while (entry + 1 < handle->count &&
		       handle->changes[(entry + 1) % CHANGES].from <= handle->given)
			entry++;
		const struct change *set = &handle->changes[entry % CHANGES];
		double real = noise(&seed) * set->gain, imaginary = noise(&seed) * set->gain;
		for (int k = 0; k < handle->signals; k++) {
			double away = handle->signal_hz[k] - set->centre;
			if (fabs(away) >= handle->rate / 2)
				continue;
			double turn = fmod(away * (handle->given / handle->rate), 1) * 2 * M_PI;
			real += handle->signal_level[k] * set->gain * cos(turn);
			imaginary += handle->signal_level[k] * set->gain * sin(turn);
		}
		double step = handle->given * handle->keyed_rate / handle->rate;
		double away = handle->keyed_hz - set->centre;
		if (handle->step_count && fabs(away) < handle->rate / 2 &&
		    handle->steps[(long long)step % handle->step_count] == '1') {
			double turn = fmod(away * (handle->given / handle->rate), 1) * 2 * M_PI;
			real += handle->keyed_level * set->gain * cos(turn);
			imaginary += handle->keyed_level * set->gain * sin(turn);
		}
		into[2 * i] = number(real);
		into[2 * i + 1] = number(imaginary);
	}
}

struct libusb_transfer *libusb_alloc_transfer(int packets)
{
	(void)packets;
	return calloc(1, sizeof(struct libusb_transfer));
}

void libusb_free_transfer(struct libusb_transfer *transfer)
{
	free(transfer);
}

int libusb_dev_mem_free(libusb_device_handle *handle, unsigned char *buffer, size_t length)
{
	(void)handle;
	(void)buffer;
	(void)length;
	return LIBUSB_ERROR_NOT_SUPPORTED;
}

int libusb_submit_transfer(struct libusb_transfer *transfer)
{
	libusb_device_handle *handle = transfer->dev_handle;
	struct waiting *entry, **end = &first;

	if (!there(handle->device))
		return LIBUSB_ERROR_NO_DEVICE;
	entry = calloc(1, sizeof *entry);
	entry->transfer = transfer;
	pthread_mutex_lock(&lock);
	if (!first) { /* what was heard while nobody waited is lost */
		long long due = (now() - handle->start) * handle->rate;
		if (due > handle->given)
			handle->given = due;
	}
	while (*end)
		end = &(*end)->next;
	*end = entry;
	pthread_mutex_unlock(&lock);
	return 0;
}

int libusb_cancel_transfer(struct libusb_transfer *transfer)
{
	int result = LIBUSB_ERROR_NOT_FOUND;
	pthread_mutex_lock(&lock);
	for (struct waiting *entry = first; entry; entry = entry->next)
		if (entry->transfer == transfer) {
			entry->cancelled = true;
			result = 0;
		}
	pthread_mutex_unlock(&lock);
	return result;
}

/* The next transfer that is over, or how long until one may be. */
static struct libusb_transfer *over(double *wait)
{
	struct waiting **at = &first;
	struct libusb_transfer *transfer;

	*wait = 0.01;
	while (*at && !(*at)->cancelled)
		at = &(*at)->next;
	if (*at) {
		(*at)->transfer->status = LIBUSB_TRANSFER_CANCELLED;
	} else if (first) {
		at = &first;
		transfer = first->transfer;
		libusb_device_handle *handle = transfer->dev_handle;
		if (fault(handle->device, "silent"))
			return NULL;
		if (!there(handle->device)) {
			transfer->status = LIBUSB_TRANSFER_NO_DEVICE;
		} else if (fault(handle->device, "errors")) {
			transfer->status = LIBUSB_TRANSFER_ERROR;
		} else {
			int samples = transfer->length / 2;
			double due = handle->start + (handle->given + samples) / handle->rate;
			double left = due - now();
			if (!(left <= 0)) {
				*wait = left < *wait ? left : *wait;
				return NULL;
			}
			hear(handle, transfer->buffer, samples);
			transfer->actual_length = transfer->length;
			transfer->status = LIBUSB_TRANSFER_COMPLETED;
			if (++handle->transfers > 20 && fault(handle->device, "crash"))
				abort();
			if (handle->transfers > 20 && fault(handle->device, "hang"))
				sleep(3600);
		}
	} else {
		return NULL;
	}
	struct waiting *gone = *at;
	transfer = gone->transfer;
	*at = gone->next;
	free(gone);
	return transfer;
}

int libusb_handle_events_timeout_completed(libusb_context *context, struct timeval *patience,
					   int *completed)
{
	double end = now() + patience->tv_sec + patience->tv_usec * 1e-6, wait;

	(void)context;
	do {
		pthread_mutex_lock(&lock);
		struct libusb_transfer *transfer = over(&wait);
		pthread_mutex_unlock(&lock);
		if (transfer) {
			transfer->callback(transfer);
			return 0;
		}
		if (completed && *completed)
			return 0;
		if (now() < end) {
			struct timespec pause = {0, (wait > 1e-5 ? wait : 1e-5) * 1e9};
			nanosleep(&pause, NULL);
		}
	} while (now() < end);
	return 0;
}

int libusb_bulk_transfer(libusb_device_handle *handle, unsigned char endpoint,
			 unsigned char *data, int length, int *given, unsigned int timeout)
{
	(void)handle;
	(void)endpoint;
	(void)data;
	(void)length;
	(void)timeout;
	*given = 0;
	return LIBUSB_ERROR_NOT_SUPPORTED;
}

/* What the module for the ESP32-S31 asks for besides. It must load, and finds none here. */

const char *libusb_error_name(int code)
{
	return code ? "LIBUSB_ERROR" : "LIBUSB_SUCCESS";
}

int libusb_get_device_speed(libusb_device *device)
{
	(void)device;
	return LIBUSB_SPEED_HIGH;
}

int libusb_handle_events_timeout(libusb_context *context, struct timeval *patience)
{
	return libusb_handle_events_timeout_completed(context, patience, NULL);
}
