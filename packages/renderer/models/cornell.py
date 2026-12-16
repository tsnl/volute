"""Write cornell.gltf, the Cornell box of renderer's tests and app, beside this script.

`python3 packages/renderer/models/cornell.py` writes it. A box of 2 by 2 by
2, its floor at y = 0, whose six walls face in and are single-sided, so that
the camera in front of it sees through the front wall, which keeps every
path inside; a light just below the ceiling, facing down; and a short block
and a tall one, turned. The colours are the Cornell box's: white walls and
blocks, the left wall red and the right green. The light is wider than the
Cornell box's and dimmer: only the BRDF draws where a path goes, and a wider
light is met more often.
"""

import base64
import json
import math
import struct
from pathlib import Path

__all__: tuple[str, ...] = ()

type Vec3 = tuple[float, float, float]

# A quad: its middle and two half edges, whose cross product is its front.
type Quad = tuple[Vec3, Vec3, Vec3]


#
# Public API
#


def main() -> None:
    parts = [(quads, MATERIALS.index(name)) for name, quads in walls().items()]
    blobs = [blob for quads, _ in parts for blob in (corners(quads), indices(quads))]
    starts = [sum(len(blob) for blob in blobs[:index]) for index in range(len(blobs))]
    document = model(b"".join(blobs), starts, [len(blob) for blob in blobs], parts)
    path = Path(__file__).with_name("cornell.gltf")
    path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")


#
# The box
#

MATERIALS = ["white", "red", "green", "light"]

COLOURS: dict[str, Vec3] = {
    "white": (0.73, 0.73, 0.73),
    "red": (0.63, 0.065, 0.05),
    "green": (0.14, 0.45, 0.09),
    "light": (0.78, 0.78, 0.78),
}

# The light's radiance, (6.8, 4.8, 1.6), as a factor and a strength: two
# fifths of the Cornell box's (17, 12, 4), over a sixth of the ceiling, not
# a twenty-third.
LIGHT = (1.0, 12.0 / 17.0, 4.0 / 17.0)

STRENGTH = 6.8

X: Vec3 = (1.0, 0.0, 0.0)
Y: Vec3 = (0.0, 1.0, 0.0)
Z: Vec3 = (0.0, 0.0, 1.0)


def walls() -> dict[str, list[Quad]]:
    return {
        "white": [
            ((0.0, 0.0, 0.0), Z, X),
            ((0.0, 2.0, 0.0), X, Z),
            ((0.0, 1.0, -1.0), X, Y),
            ((0.0, 1.0, 1.0), Y, X),
            *block((0.4, 0.42), 0.3, 0.6, -0.3),
            *block((-0.4, -0.35), 0.3, 1.2, 0.3),
        ],
        "red": [((-1.0, 1.0, 0.0), Y, Z)],
        "green": [((1.0, 1.0, 0.0), Z, Y)],
        "light": [((0.0, 1.99, 0.0), scaled(X, 0.4), scaled(Z, 0.4))],
    }


def block(
    middle: tuple[float, float], half: float, height: float, turn: float
) -> list[Quad]:
    """A block on the floor, `half` its half width, turned by `turn` about y: its top and four sides, facing out."""
    across = scaled((math.cos(turn), 0.0, -math.sin(turn)), half)
    along = scaled((math.sin(turn), 0.0, math.cos(turn)), half)
    up = scaled(Y, height / 2)
    centre = (middle[0], height / 2, middle[1])
    return [
        (plus(centre, up), along, across),
        (plus(centre, across), up, along),
        (plus(centre, scaled(across, -1.0)), along, up),
        (plus(centre, along), across, up),
        (plus(centre, scaled(along, -1.0)), up, across),
    ]


def plus(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def scaled(a: Vec3, k: float) -> Vec3:
    return (a[0] * k, a[1] * k, a[2] * k)


#
# glTF
#


def corners(quads: list[Quad]) -> bytes:
    """Each quad's corners, counter-clockwise seen from its front."""
    return b"".join(
        struct.pack("<3f", *plus(plus(middle, scaled(u, su)), scaled(v, sv)))
        for middle, u, v in quads
        for su, sv in ((-1.0, -1.0), (1.0, -1.0), (1.0, 1.0), (-1.0, 1.0))
    )


def indices(quads: list[Quad]) -> bytes:
    return b"".join(
        struct.pack("<6H", *(4 * quad + corner for corner in (0, 1, 2, 0, 2, 3)))
        for quad in range(len(quads))
    )


def model(
    buffer: bytes,
    starts: list[int],
    lengths: list[int],
    parts: list[tuple[list[Quad], int]],
) -> dict[str, object]:
    data = base64.b64encode(buffer).decode("ascii")
    return {
        "asset": {"version": "2.0", "generator": "packages/renderer/models/cornell.py"},
        "extensionsUsed": ["KHR_materials_emissive_strength"],
        "scene": 0,
        "scenes": [{"nodes": [0, 1]}],
        "nodes": [{"mesh": 0}, {"camera": 0, "translation": [0, 1, 3.75]}],
        "cameras": [
            {"type": "perspective", "perspective": {"yfov": 0.6911, "znear": 0.1}}
        ],
        "meshes": [
            {
                "primitives": [
                    {
                        "attributes": {"POSITION": 2 * index},
                        "indices": 2 * index + 1,
                        "material": material,
                    }
                    for index, (_, material) in enumerate(parts)
                ]
            }
        ],
        "materials": [material(name) for name in MATERIALS],
        "accessors": [
            accessor
            for index, (quads, _) in enumerate(parts)
            for accessor in (
                {
                    "bufferView": 2 * index,
                    "componentType": 5126,
                    "count": 4 * len(quads),
                    "type": "VEC3",
                }
                | bounds(corners(quads)),
                {
                    "bufferView": 2 * index + 1,
                    "componentType": 5123,
                    "count": 6 * len(quads),
                    "type": "SCALAR",
                },
            )
        ],
        "bufferViews": [
            {"buffer": 0, "byteOffset": start, "byteLength": length}
            for start, length in zip(starts, lengths, strict=True)
        ],
        "buffers": [
            {
                "byteLength": len(buffer),
                "uri": f"data:application/octet-stream;base64,{data}",
            }
        ],
    }


def material(name: str) -> dict[str, object]:
    colour = COLOURS[name]
    plain: dict[str, object] = {
        "name": name,
        "pbrMetallicRoughness": {
            "baseColorFactor": [*colour, 1.0],
            "metallicFactor": 0.0,
            "roughnessFactor": 1.0,
        },
    }
    if name != "light":
        return plain
    return plain | {
        "emissiveFactor": list(LIGHT),
        "extensions": {
            "KHR_materials_emissive_strength": {"emissiveStrength": STRENGTH}
        },
    }


def bounds(corners: bytes) -> dict[str, object]:
    """The least and greatest of each axis of the corners, as glTF asks of a position."""
    points = list(struct.iter_unpack("<3f", corners))
    return {
        "min": [min(point[axis] for point in points) for axis in range(3)],
        "max": [max(point[axis] for point in points) for axis in range(3)],
    }


if __name__ == "__main__":
    main()
