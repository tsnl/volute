/* The externs of images.volute: stb_image reads a picture from the bytes of a
   file, stb_image_write writes one as them, and stb_image_resize2 halves one. */

#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "volute_runtime.h"

#define STB_IMAGE_IMPLEMENTATION
#define STB_IMAGE_STATIC
#define STBI_NO_STDIO
#define STBI_FAILURE_USERMSG
#include "stb_image.h"

/* Its writer of Radiance HDR is one of what STBI_WRITE_NO_STDIO leaves out. */
#define STB_IMAGE_WRITE_IMPLEMENTATION
#define STB_IMAGE_WRITE_STATIC
#include "stb_image_write.h"

#define STB_IMAGE_RESIZE_IMPLEMENTATION
#define STB_IMAGE_RESIZE_STATIC
#include "stb_image_resize2.h"

/* `Image(T)`. */
typedef struct {
    size_t width;
    size_t height;
    size_t channels;
    VoluteSpan samples;
} Image;

/* `Result(Image(T), Text)`. */
typedef VOLUTE_RESULT(Image, VoluteSpan) Decoded;

/* `Format`. */
typedef union {
    uint32_t tag;
    struct {
        uint32_t tag;
        uint8_t quality;
    } jpeg;
} Format;

enum { FORMAT_PNG, FORMAT_JPEG, FORMAT_BMP, FORMAT_TGA };

static void die(const char *problem) {
    fprintf(stderr, "images: %s\n", problem);
    abort();
}

/*
 * Decoding
 */

/* stb_image takes a length as an int. A file longer than one is cut short,
   which leaves no picture or the whole of one. */
static int length_of(const VoluteSpan *bytes) {
    return bytes->len > INT_MAX ? INT_MAX : (int)bytes->len;
}

/* The picture that stb_image made `samples` of, or why it made none. */
static void decoded(Decoded *out, void *samples, int width, int height, int channels, size_t size,
                    const char *type_name) {
    if (!samples) {
        const char *why = stbi_failure_reason();
        out->err.tag = VOLUTE_ERR;
        out->err.error = (VoluteSpan){ (const uint8_t *)why, strlen(why), NULL };
        return;
    }
    size_t count = (size_t)width * (size_t)height * (size_t)channels;
    out->ok.tag = VOLUTE_OK;
    out->ok.value.width = (size_t)width;
    out->ok.value.height = (size_t)height;
    out->ok.value.channels = (size_t)channels;
    memcpy(volute_alloc_span(&out->ok.value.samples, count, size, type_name), samples, count * size);
    stbi_image_free(samples);
}

/* With `channels` channels, or, for 0, those the file has. */
void volute_images__decode(Decoded *out, const VoluteSpan *bytes, size_t channels) {
    if (channels > 4) die("a picture has from 1 to 4 channels");
    int width, height, found;
    stbi_uc *samples = stbi_load_from_memory(bytes->data, length_of(bytes), &width, &height, &found, (int)channels);
    decoded(out, samples, width, height, channels ? (int)channels : found, sizeof *samples, "Span(u8)");
}

void volute_images__decode_linear(Decoded *out, const VoluteSpan *bytes) {
    int width, height, channels;
    float *samples = stbi_loadf_from_memory(bytes->data, length_of(bytes), &width, &height, &channels, 0);
    decoded(out, samples, width, height, channels, sizeof *samples, "Span(f32)");
}

/*
 * Encoding
 */

/* stb_image_write and stb_image_resize2 count in ints, and the first adds a
   byte to each row of a PNG. */
enum { MOST_SAMPLES = 1 << 29 };

static void check_shape(const Image *image) {
    size_t most = MOST_SAMPLES;
    if (image->channels < 1 || image->channels > 4) die("a picture has from 1 to 4 channels");
    if (!image->width || !image->height) die("a picture to encode or halve has a pixel");
    if (image->width > most || image->height > most || image->samples.len > most) {
        die("a picture to encode or halve has at most 2^29 samples");
    }
    if (image->width * image->height * image->channels != image->samples.len) {
        die("a picture has a sample for each channel of each pixel");
    }
}

/* What stb_image_write has written so far. */
typedef struct {
    uint8_t *bytes;
    size_t length;
    size_t capacity;
} Written;

static void append(void *context, void *data, int size) {
    Written *written = context;
    size_t length = written->length + (size_t)size;
    if (length > written->capacity) {
        written->capacity = length > 2 * written->capacity ? length : 2 * written->capacity;
        written->bytes = realloc(written->bytes, written->capacity);
        if (!written->bytes) die("out of host memory");
    }
    memcpy(written->bytes + written->length, data, (size_t)size);
    written->length = length;
}

/* The file that stb_image_write wrote, which it says it did. */
static void encoded(VoluteSpan *out, Written *written, int is_written) {
    if (!is_written) die("out of host memory");
    memcpy(volute_alloc_span(out, written->length, 1, "Span(u8)"), written->bytes, written->length);
    free(written->bytes);
}

void volute_images__encode(VoluteSpan *out, const Image *image, const Format *format) {
    check_shape(image);
    Written written = { 0 };
    int width = (int)image->width, height = (int)image->height, channels = (int)image->channels;
    const void *samples = image->samples.data;
    int is_written;
    switch (format->tag) {
    case FORMAT_PNG:
        is_written = stbi_write_png_to_func(append, &written, width, height, channels, samples, width * channels);
        break;
    case FORMAT_JPEG:
        is_written = stbi_write_jpg_to_func(append, &written, width, height, channels, samples, format->jpeg.quality);
        break;
    case FORMAT_BMP:
        is_written = stbi_write_bmp_to_func(append, &written, width, height, channels, samples);
        break;
    default:
        is_written = stbi_write_tga_to_func(append, &written, width, height, channels, samples);
    }
    encoded(out, &written, is_written);
}

void volute_images__encode_hdr(VoluteSpan *out, const Image *image) {
    check_shape(image);
    Written written = { 0 };
    int is_written = stbi_write_hdr_to_func(append, &written, (int)image->width, (int)image->height,
                                            (int)image->channels, (const float *)image->samples.data);
    encoded(out, &written, is_written);
}

/*
 * Halving
 */

/* How stb_image_resize2 takes a picture's channels: as colour in sRGB, with
   an alpha in linear light that weighs it, or as numbers that stand alone. */
static stbir_pixel_layout layout_of(size_t channels, bool srgb) {
    static const stbir_pixel_layout colours[] = { STBIR_1CHANNEL, STBIR_RA, STBIR_RGB, STBIR_RGBA };
    static const stbir_pixel_layout numbers[] = { STBIR_1CHANNEL, STBIR_2CHANNEL, STBIR_RGB, STBIR_4CHANNEL };
    return (srgb ? colours : numbers)[channels - 1];
}

static size_t half(size_t length) {
    return length > 1 ? length / 2 : 1;
}

void volute_images__halved(Image *out, const Image *image, bool srgb) {
    check_shape(image);
    out->width = half(image->width);
    out->height = half(image->height);
    out->channels = image->channels;
    void *samples = volute_alloc_span(&out->samples, out->width * out->height * out->channels, 1, "Span(u8)");
    if (!stbir_resize(image->samples.data, (int)image->width, (int)image->height, 0, samples, (int)out->width,
                      (int)out->height, 0, layout_of(image->channels, srgb),
                      srgb ? STBIR_TYPE_UINT8_SRGB : STBIR_TYPE_UINT8, STBIR_EDGE_CLAMP, STBIR_FILTER_BOX)) {
        die("out of host memory");
    }
}
