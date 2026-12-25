"""Narrow PNG transport for the already projected Canvas.image output."""

import base64
import io
import struct

from PIL import Image

from starplot.interactive.scene_validation import DEFAULT_LOADER_LIMITS

# One Arrow uint8 row per compressed byte. Never put the data URI in a
# descriptor: a real projected photo exceeds the manifest and string limits.
MAX_PNG_BYTES = DEFAULT_LOADER_LIMITS.max_layer_rows
MAX_IMAGES = 4
_PREFIX = "data:image/png;base64,"


def decode_image(href):
    if (
        not isinstance(href, str)
        or not href.startswith(_PREFIX)
        or len(href) - len(_PREFIX) > 4 * ((MAX_PNG_BYTES + 2) // 3)
    ):
        raise ValueError("expected a bounded embedded PNG overlay")
    try:
        png = base64.b64decode(href[len(_PREFIX) :], validate=True)
    except ValueError as exc:
        raise ValueError("invalid PNG base64") from exc
    validate_png(png)
    return png


def validate_png(data):
    # Permit only the static, non-interlaced RGB(A) profile emitted by
    # Starplot, excluding animation and compressed ancillary data. Bound
    # dimensions before handing anything to an image decoder.
    view = memoryview(data)
    if view.ndim != 1 or view.format != "B" or not 57 <= len(view) <= MAX_PNG_BYTES:
        raise ValueError("invalid PNG payload size or type")
    if view[:16] != bytes.fromhex("89504e470d0a1a0a0000000d49484452"):
        raise ValueError("invalid PNG signature or header")
    width, height = struct.unpack_from(">II", view, 16)
    if (
        not 0 < width <= 8192
        or not 0 < height <= 8192
        or width * height > 4096**2
        or view[24] != 8
        or view[25] not in (2, 6)
        or any(view[26:29])
    ):
        raise ValueError("unsupported PNG dimensions or format")
    offset = 33
    while offset + 12 <= len(view) and view[offset + 4 : offset + 8] == b"IDAT":
        offset += 12 + struct.unpack_from(">I", view, offset)[0]
    if offset == 33 or view[offset:] != bytes.fromhex("0000000049454e44ae426082"):
        raise ValueError("invalid PNG content")
    try:
        with Image.open(io.BytesIO(view), formats=["PNG"]) as image:
            image.verify()
    except (OSError, SyntaxError) as exc:
        raise ValueError("invalid PNG data") from exc
