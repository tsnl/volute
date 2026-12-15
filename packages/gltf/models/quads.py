"""Write quads.gltf, a model for packages/gltf's tests, beside this script.

`python3 packages/gltf/models/quads.py` writes it. Its one buffer is a `data:`
URI that holds a square's corners, with their positions and uvs in one view
and their normals and tangents in two more, the square's triangles as `u8`
indices and as `u32` ones, the same square as triangles of corners of their
own, with uvs of normalized `u16`s, and a PNG of 2 by 2 pixels. Its default
scene places the square turned, moved, and mirrored, and a camera. Its
second picture is a file beside it, `Cesium Logo Flat.png`, whose URI writes
each space as `%20`.
"""

import base64
import json
import struct
import zlib
from collections.abc import Mapping, Sequence
from pathlib import Path

__all__: tuple[str, ...] = ()

type Json = Mapping[str, Json] | Sequence[Json] | str | int | float | bool


#
# Public API
#


def main() -> None:
    views = [
        b"".join(
            struct.pack("<5f", *position, *uv)
            for position, uv in zip(CORNERS, UVS, strict=True)
        ),
        struct.pack("<12f", *[0.0, 0.0, 1.0] * 4),
        struct.pack("<16f", *[1.0, 0.0, 0.0, 1.0] * 4),
        bytes(TRIANGLES),
        struct.pack(
            "<18f", *[number for corner in TRIANGLES for number in CORNERS[corner]]
        ),
        struct.pack(
            "<12H",
            *[round(65535 * number) for corner in TRIANGLES for number in UVS[corner]],
        ),
        struct.pack("<6I", *TRIANGLES),
        png(),
    ]
    starts = [sum(padded(len(view)) for view in views[:index]) for index in range(8)]
    buffer = b"".join(view + bytes(padded(len(view)) - len(view)) for view in views)
    document = model(buffer, starts, [len(view) for view in views])
    path = Path(__file__).with_name("quads.gltf")
    path.write_text(written(document, "") + "\n", encoding="utf-8")


#
# The model
#

CORNERS = [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (1.0, 1.0, 0.0), (0.0, 1.0, 0.0)]

# The picture's v runs down it, as glTF's does.
UVS = [(0.0, 1.0), (1.0, 1.0), (1.0, 0.0), (0.0, 0.0)]

TRIANGLES = [0, 1, 2, 0, 2, 3]

EMISSIVE_STRENGTH = "KHR_materials_emissive_strength"


def model(buffer: bytes, starts: list[int], lengths: list[int]) -> Json:
    views: list[Json] = [
        {"buffer": 0, "byteOffset": start, "byteLength": length}
        | ({"byteStride": 20} if start == 0 else {})
        for start, length in zip(starts, lengths, strict=True)
    ]
    data = base64.b64encode(buffer).decode("ascii")
    return {
        "asset": {"version": "2.0", "generator": "packages/gltf/models/quads.py"},
        "extensionsUsed": [EMISSIVE_STRENGTH],
        "extensionsRequired": [EMISSIVE_STRENGTH],
        "scene": 1,
        "scenes": [{"nodes": [5]}, {"nodes": [0, 1, 3, 4, 6]}],
        "nodes": [
            {
                "name": "Turned",
                "mesh": 0,
                "translation": [0, 0, -2],
                "rotation": [0, 0.7071068, 0, 0.7071068],
                "scale": [2, 2, 2],
            },
            {
                "name": "Moved",
                "mesh": 1,
                "matrix": [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 4, 0, 0, 1],
                "children": [2],
            },
            {"name": "Mirrored", "mesh": 0, "scale": [-1, 1, 1]},
            {"name": "Eye", "camera": 0, "translation": [0, 1, 5]},
            {"name": "Plain", "mesh": 2},
            {"name": "Elsewhere", "mesh": 0},
            {"name": "Flat", "camera": 1},
        ],
        "cameras": [
            {"type": "perspective", "perspective": {"yfov": 0.8, "znear": 0.1}},
            {
                "type": "orthographic",
                "orthographic": {"xmag": 1, "ymag": 1, "znear": 0.1, "zfar": 10},
            },
        ],
        "meshes": [
            {
                "name": "Card",
                "primitives": [
                    {
                        "attributes": {
                            "POSITION": 0,
                            "TEXCOORD_0": 1,
                            "NORMAL": 2,
                            "TANGENT": 3,
                        },
                        "indices": 4,
                        "material": 0,
                    }
                ],
            },
            {
                "name": "Bare",
                "primitives": [
                    {"attributes": {"POSITION": 5, "TEXCOORD_0": 6}, "material": 1}
                ],
            },
            {
                "name": "Plain",
                "primitives": [
                    {
                        "attributes": {"POSITION": 0, "NORMAL": 2},
                        "indices": 7,
                        "mode": 4,
                    }
                ],
            },
        ],
        "materials": [
            {
                "name": "Leaf",
                "pbrMetallicRoughness": {
                    "baseColorFactor": [0.5, 1, 0.5, 1],
                    "baseColorTexture": {"index": 0},
                },
                "alphaMode": "MASK",
                "alphaCutoff": 0.25,
                "doubleSided": True,
            },
            {
                "name": "Glow",
                "pbrMetallicRoughness": {
                    "metallicFactor": 0.25,
                    "roughnessFactor": 0.75,
                    "metallicRoughnessTexture": {"index": 1},
                },
                "normalTexture": {"index": 1, "scale": 0.5},
                "emissiveTexture": {"index": 0},
                "emissiveFactor": [1, 0.5, 0.25],
                "extensions": {EMISSIVE_STRENGTH: {"emissiveStrength": 4}},
                "alphaMode": "MASK",
                "alphaCutoff": 0.75,
            },
            {
                "name": "Glass",
                "pbrMetallicRoughness": {"baseColorFactor": [1, 1, 1, 0.5]},
                "alphaMode": "BLEND",
            },
        ],
        "textures": [{"source": 0, "sampler": 0}, {"source": 1}],
        "samplers": [{"wrapS": 33071, "wrapT": 33648}],
        "images": [
            {"bufferView": 7, "mimeType": "image/png"},
            {"uri": "Cesium%20Logo%20Flat.png"},
        ],
        "accessors": [
            accessor(0, 0, 5126, 4, "VEC3") | {"min": [0, 0, 0], "max": [1, 1, 0]},
            accessor(0, 12, 5126, 4, "VEC2"),
            accessor(1, 0, 5126, 4, "VEC3"),
            accessor(2, 0, 5126, 4, "VEC4"),
            accessor(3, 0, 5121, 6, "SCALAR"),
            accessor(4, 0, 5126, 6, "VEC3") | {"min": [0, 0, 0], "max": [1, 1, 0]},
            accessor(5, 0, 5123, 6, "VEC2") | {"normalized": True},
            accessor(6, 0, 5125, 6, "SCALAR"),
        ],
        "bufferViews": views,
        "buffers": [
            {
                "byteLength": len(buffer),
                "uri": f"data:application/octet-stream;base64,{data}",
            }
        ],
    }


def accessor(
    view: int,
    start: int,
    component_type: int,
    count: int,
    kind: str,
) -> dict[str, Json]:
    return {
        "bufferView": view,
        "byteOffset": start,
        "componentType": component_type,
        "count": count,
        "type": kind,
    }


#
# Text and bytes
#


def written(value: Json, indent: str) -> str:
    """`value` as JSON, with an array of numbers or of strings on one line."""
    inner = indent + "  "
    match value:
        case dict():
            members = [
                f"{inner}{json.dumps(name)}: {written(item, inner)}"
                for name, item in value.items()
            ]
            return "{\n" + ",\n".join(members) + f"\n{indent}}}"
        case list() if any(isinstance(item, dict) for item in value):
            items = [inner + written(item, inner) for item in value]
            return "[\n" + ",\n".join(items) + f"\n{indent}]"
        case _:
            return json.dumps(value)


def padded(length: int) -> int:
    return (length + 3) // 4 * 4


def png() -> bytes:
    """Red, green, blue and white, of alphas 255, 128, 64 and 0."""
    rows = b"\0\xff\0\0\xff\0\xff\0\x80" + b"\0\0\0\xff\x40\xff\xff\xff\0"
    header = struct.pack(">2I5B", 2, 2, 8, 6, 0, 0, 0)
    chunks = ((b"IHDR", header), (b"IDAT", zlib.compress(rows)), (b"IEND", b""))
    return b"\x89PNG\r\n\x1a\n" + b"".join(chunk(*it) for it in chunks)


def chunk(kind: bytes, data: bytes) -> bytes:
    checksum = struct.pack(">I", zlib.crc32(kind + data))
    return struct.pack(">I", len(data)) + kind + data + checksum


if __name__ == "__main__":
    main()
