"""Check the phone's native libraries with the app's own code. Not part of any APK that is given out.

Phone: append this file to phone.py in a disposable copy of the source, build with -PsideBySide=true and put a
folder ``files/audit`` into org.fotothiki.dev with ``run-as`` before starting it. Computer: run
``python mobile/app/check_android_wheels.py <folder>`` to get the pictures to compare with.
The folder holds ``photo.jpg``, ``photo.png``, a RAW file ``raw.*`` and, for the network part, ``sftp.json``
(host, port, user, folder), ``key`` and ``known_hosts`` of a throwaway server. Results: ``result.json`` and
``out-*.png``.
"""


def _audit(folder):
    import json
    import os
    import sys
    import time
    import traceback
    from io import BytesIO
    from pathlib import Path

    import numpy as np
    from PIL import Image, ImageMath

    from fotothiki.core import decode, develop, grade, library, preview, thumbnails

    phone = hasattr(sys, "getandroidapilevel")
    result = {}

    def step(name, function):
        began = time.perf_counter()
        try:
            value = function()
            result[name] = {"ok": True, "ms": round((time.perf_counter() - began) * 1000), "value": value}
        except Exception:
            result[name] = {"ok": False, "error": traceback.format_exc()[-900:]}

    def versions():
        import bcrypt
        import cffi
        import cryptography
        import nacl
        import paramiko
        import PIL
        import rawpy
        from PIL import features
        return {"numpy": np.__version__, "pillow": PIL.__version__, "rawpy": rawpy.__version__,
                "libraw": rawpy.libraw_version, "paramiko": paramiko.__version__,
                "cryptography": cryptography.__version__, "bcrypt": bcrypt.__version__, "nacl": nacl.__version__,
                "cffi": cffi.__version__, "jpeg": features.check("jpg"), "turbo": features.version("libjpeg_turbo"),
                "zlib": features.check("zlib")}

    def formats():
        data = (np.indices((97, 131)).sum(0)[..., None] * np.array([1, 2, 3]) % 256).astype(np.uint8)
        done = []
        for fmt, options in (("PNG", {}), ("PNG", {"optimize": True}), ("TIFF", {}), ("BMP", {}), ("PPM", {}),
                             ("GIF", {}), ("JPEG", {"quality": 95, "subsampling": 0}),
                             ("JPEG", {"quality": 95, "progressive": True, "optimize": True})):
            buf = BytesIO()
            Image.fromarray(data).save(buf, fmt, **options)
            back = np.asarray(Image.open(buf).convert("RGB")).astype(int)
            assert back.shape == data.shape
            if fmt not in ("JPEG", "GIF"):
                assert (back == data).all(), fmt
            done.append(fmt)
        for mode in ("L", "CMYK", "RGBA", "I;16"):
            Image.new(mode, (9, 9)).resize((5, 5))
        return done

    def imagemath():
        a, b = Image.new("I", (1, 1), -(2**31)), Image.new("I", (1, 1), -1)
        assert ImageMath.lambda_eval(lambda x: x["a"] / x["b"], a=a, b=b).getpixel((0, 0)) == -(2**31)
        assert ImageMath.lambda_eval(lambda x: x["a"] % x["b"], a=a, b=b).getpixel((0, 0)) == 0

    look = develop.EditSettings(exposure=0.4, contrast=20, highlights=-40, shadows=35, whites=5, blacks=-10)

    def picture(name, array):
        Image.fromarray(array).save(folder / f"out-{name}.png")
        return [list(array.shape), round(float(array.mean()), 3)]

    def edited(path):
        source = decode.load_source(path, half_size=True)
        auto = develop.auto_settings(source.linear, source.scene_referred)
        picture(path.stem + "-" + path.suffix[1:].lower(), develop.render_full(source.linear[::2, ::2].copy(), look, source.scene_referred))
        return {"auto": [auto.exposure, auto.contrast, auto.highlights, auto.shadows, auto.whites, auto.blacks]}

    def thumb(path):
        return picture("thumb-" + path.suffix[1:].lower(), np.asarray(thumbnails.render_thumbnail(path).convert("RGB")))

    def stored(path):
        data = preview.make(path)
        return [len(data), list(preview.read(BytesIO(data).getvalue()).linear.shape)]

    def presets():
        colour = grade.Grade.from_dict({"saturation": 20, "curve": [[0, 10], [128, 140], [255, 250]]})
        rgb = np.asarray(Image.open(folder / "photo.jpg").convert("RGB").resize((600, 400)), dtype=np.float32) / 255
        out = grade.apply(rgb, colour)
        return picture("grade", out if out.dtype == np.uint8 else (np.clip(out, 0, 1) * 255 + 0.5).astype(np.uint8))

    def webp():
        from phone_editor import display_webp
        image = Image.open(folder / "photo.jpg").convert("RGB").resize((800, 600))
        display_webp(image, folder / "out.webp")
        head = (folder / "out.webp").read_bytes()[:12]
        assert head[:4] == b"RIFF" and head[8:] == b"WEBP"
        return (folder / "out.webp").stat().st_size

    def sftp():
        from fotothiki.core.storage.sftp import SftpStorage
        given = json.loads((folder / "sftp.json").read_text())
        store = SftpStorage(given["host"], given["port"], given["user"], given["folder"], folder / "key", folder / "known_hosts")
        try:
            data = os.urandom(3_000_000)
            name = "check-" + os.urandom(4).hex() + "/data.bin"
            store.write(name, BytesIO(data), len(data), only_if_absent=True)
            assert b"".join(store.read(name)) == data
            assert name in [e.path for e in store.list(recursive=True)]
            store.move(name, name + ".moved")
            assert store.delete(name + ".moved") and store.stat(name) is None
        finally:
            store.close()

    step("versions", versions)
    step("formats", formats)
    step("imagemath", imagemath)
    for path in sorted(folder.iterdir()):
        if path.suffix.lower() in (".jpg", ".png") and path.stem == "photo" or library.is_raw(path):
            step("edited " + path.name, lambda: edited(path))
            step("thumb " + path.name, lambda: thumb(path))
            if library.is_raw(path):
                step("preview " + path.name, lambda: stored(path))
    step("presets", presets)
    step("webp", webp)
    if (folder / "sftp.json").exists():
        step("sftp", sftp)
    result["phone"] = phone
    (folder / "result.json").write_text(json.dumps(result, indent=1))
    print("FOTOTHIKI_AUDIT", "OK" if all(v["ok"] for v in result.values() if isinstance(v, dict)) else "FAILED", flush=True)


def _audit_start():
    import sys
    from pathlib import Path

    if hasattr(sys, "getandroidapilevel"):
        from java import jclass
        app = jclass("com.chaquo.python.Python").getPlatform().getApplication()
        folder = Path(str(app.getFilesDir())) / "audit"
        if folder.is_dir():
            _audit(folder)
    else:
        repo = Path(__file__).resolve().parents[2]
        sys.path[:0] = [str(repo / "src"), str(repo / "mobile/app/android/app/src/main/python")]
        _audit(Path(sys.argv[1]).resolve())


_audit_start()
