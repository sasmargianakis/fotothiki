"""Generate a small uncompressed RGGB sensor mosaic for emulator checks. No camera data."""
from pathlib import Path
import struct
import sys

import numpy as np
from PIL import Image, TiffImagePlugin

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from fotothiki.core import decode, develop


def mosaic(width, height):
    y, x = np.indices((height, width))
    # Blue sky, green field, bright disc and a stepped exposure scale.
    sky = y < height * .63
    rgb = np.where(sky[..., None], [4000, 17000, 38000], [4000, 22000, 5500])
    rgb[(x - width * .7)**2 + (y - height * .3)**2 < (height * .14)**2] = [60000, 47000, 16000]
    scale = (x * 12 // width + 1) * 4500
    rgb = np.where((y > height * .85)[..., None], scale[..., None], rgb)
    return rgb[y, x, x % 2 + y % 2].astype("<u2")


def sample():
    w, h = 1200, 800
    raw = mosaic(w, h)
    tags = TiffImagePlugin.ImageFileDirectory_v2()
    # TIFF strip and DNG colour filter array, D65 matrix and neutral point.
    for key, value in {
        254: 0, 256: w, 257: h, 258: 16, 259: 1, 262: 32803, 271: "Synthetic",
        272: "Fixture", 273: 0, 274: 1, 277: 1, 278: h, 279: raw.nbytes,
        284: 1, 33421: (2, 2), 33422: bytes([0, 1, 1, 2]),
        50706: bytes([1, 4, 0, 0]), 50707: bytes([1, 1, 0, 0]),
        50708: "Synthetic Fixture", 50717: 65535, 50778: 21,
    }.items():
        tags[key] = value
    tags.tagtype[50721] = 10
    tags[50721] = tuple(TiffImagePlugin.IFDRational(i, 10000) for i in
                        [32406, -15372, -4986, -9689, 18758, 415, 557, -2040, 10570])
    tags.tagtype[50728] = 5
    tags[50728] = (TiffImagePlugin.IFDRational(1),) * 3
    header = struct.pack("<2sHI", b"II", 42, 8) + tags.tobytes(offset=8)
    # Pillow adds the end of the directory to strip offset 273.
    return header + raw.tobytes()


if __name__ == "__main__":
    folder = Path(__file__).parent / "build" / "generated"
    folder.mkdir(exist_ok=True, parents=True)
    file = folder / "Mosaic.dng"
    file.write_bytes(sample())
    src = decode.load_source(file)
    assert src.scene_referred and src.full_size == (1200, 800)
    print(file, src.full_size, src.linear.dtype, src.linear.min(), src.linear.max())
    rendered = develop.render_full(src.linear, develop.EditSettings(), src.scene_referred)
    assert rendered.std() > 25
    Image.fromarray(rendered).save(folder / "Reference.jpg", quality=95)
