/* The extern of bcn.volute: stb_dxt compresses each block of 4 by 4 texels
   of a picture. */

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "volute_runtime.h"

#define STB_DXT_IMPLEMENTATION
#define STB_DXT_STATIC
#include "stb_dxt.h"

/* `images.Image(u8)`. */
typedef struct {
    size_t width;
    size_t height;
    size_t channels;
    VoluteSpan samples;
} Image;

/* `Format`, whose cases hold nothing. */
typedef struct {
    uint32_t tag;
} Format;

static void die(const char *problem) {
    fprintf(stderr, "bcn: %s\n", problem);
    abort();
}

/*
 * Formats
 */

/* A format's block, made of the first `channels` samples of each of its
   texels, one texel after another. */
typedef struct {
    size_t channels;
    size_t block_bytes;
    void (*compress)(unsigned char *block, const unsigned char *texels);
} Encoder;

/* stb_dxt reads colour from four bytes a texel, the last an alpha that is
   the same in each. */
static void compress_bc1(unsigned char *block, const unsigned char *texels) {
    unsigned char opaque[16][4];
    for (int texel = 0; texel < 16; texel++) {
        memcpy(opaque[texel], texels + 3 * texel, 3);
        opaque[texel][3] = 255;
    }
    stb_compress_dxt_block(block, opaque[0], 0, STB_DXT_HIGHQUAL);
}

static void compress_bc3(unsigned char *block, const unsigned char *texels) {
    stb_compress_dxt_block(block, texels, 1, STB_DXT_HIGHQUAL);
}

/* In the order of `Format`'s cases. */
static const Encoder encoders[] = {
    { 3, 8, compress_bc1 },
    { 4, 16, compress_bc3 },
    { 1, 8, stb_compress_bc4_block },
    { 2, 16, stb_compress_bc5_block },
};

/*
 * Blocks
 */

/* stb_dxt reads each block whole: a picture has the samples it says it has,
   and the channels its format reads. Its sides are so bounded that the
   samples are counted without overflow. */
enum { MOST_SIDE = 1 << 29 };

static void check_shape(const Image *image, size_t channels) {
    size_t most = MOST_SIDE;
    if (image->channels < channels || image->channels > 4) {
        die("a picture has from 1 to 4 channels, and those its format reads");
    }
    if (image->width > most || image->height > most) die("a picture to encode is at most 2^29 pixels wide and high");
    if (image->width * image->height * image->channels != image->samples.len) {
        die("a picture has a sample for each channel of each pixel");
    }
}

static size_t within(size_t at, size_t length) {
    return at < length ? at : length - 1;
}

/* The block whose first texel is at `x`, `y`, a row after another, where the
   picture's last row and column stand for those past its edge. */
static void gather(unsigned char *texels, const Image *image, size_t x, size_t y, size_t channels) {
    for (size_t row = 0; row < 4; row++) {
        for (size_t column = 0; column < 4; column++) {
            size_t texel = within(y + row, image->height) * image->width + within(x + column, image->width);
            memcpy(texels + (4 * row + column) * channels, image->samples.data + texel * image->channels, channels);
        }
    }
}

void volute_bcn__encoded(VoluteSpan *out, const Image *image, const Format *format) {
    const Encoder *encoder = &encoders[format->tag];
    check_shape(image, encoder->channels);
    size_t wide = (image->width + 3) / 4, high = (image->height + 3) / 4;
    unsigned char *blocks = volute_alloc_span(out, wide * high * encoder->block_bytes, 1, "Span(u8)");
    unsigned char texels[16 * 4];
    for (size_t y = 0; y < high; y++) {
        for (size_t x = 0; x < wide; x++) {
            gather(texels, image, 4 * x, 4 * y, encoder->channels);
            encoder->compress(blocks + (y * wide + x) * encoder->block_bytes, texels);
        }
    }
}
