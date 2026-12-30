"""Cross-build the phone's JPEG/PNG Pillow with the web ImageMath fix."""
import ast
import base64
import hashlib
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
import zipfile

HERE = Path(__file__).resolve().parent
NDK = Path(os.environ.get("ANDROID_HOME", Path.home() / "Android/Sdk")) / "ndk/27.3.13750724"
CC = next(NDK.glob("toolchains/llvm/prebuilt/*/bin/clang"))
TARGET = "3.13.16-0"
ABIS = {
    "arm64-v8a": ("aarch64", "fae8cfd4d3910b6f978b22279fe820c0c6ba49d0ea20f7b106aa6130f1c8f355"),
    "x86_64": ("x86_64", "77a6a3325aff0a171c36c11c8c3b2204a53783a3d42c29cff10a5ddecee5bfb6"),
}


# CPython's own flags for extensions (no asserts, defined signed overflow) and the NDK's usual hardening.
CFLAGS = ["-O2", "-DNDEBUG", "-fno-strict-overflow", "-fstack-protector-strong", "-D_FORTIFY_SOURCE=2"]


def fetch(url, digest):
    cache = Path(os.environ.get("FOTOTHIKI_ANDROID_BUILD", Path.home() / "Android/fotothiki-build")) / "dl"
    cache.mkdir(parents=True, exist_ok=True)
    file = cache / url.split("/")[-1]
    if not file.exists():
        with tempfile.NamedTemporaryFile(dir=cache) as tmp:
            subprocess.run(["curl", "-fsSL", url, "-o", tmp.name], check=True)
            data = Path(tmp.name).read_bytes()
            if hashlib.sha256(data).hexdigest() != digest:
                raise ValueError(url)
            file.write_bytes(data)
    if hashlib.sha256(file.read_bytes()).hexdigest() != digest:
        raise ValueError(file)
    return file


def pack(src, out, abi, extensions):
    tag = "cp313-cp313-android_24_" + abi.replace("-", "_")
    dist = "pillow-13.0.0+fotothiki.1"
    info = dist + ".dist-info"
    files = {"PIL/" + p.name: p.read_bytes() for p in (src / "PIL").glob("*.py")}
    files.update({"PIL/" + p.name: p.read_bytes() for p in extensions})
    files[info + "/LICENSE"] = (src.parent / "LICENSE").read_bytes()
    files[info + "/METADATA"] = b"Metadata-Version: 2.1\nName: pillow\nVersion: 13.0.0+fotothiki.1\n"
    files[info + "/WHEEL"] = f"Wheel-Version: 1.0\nGenerator: fotothiki\nRoot-Is-Purelib: false\nTag: {tag}\n".encode()
    records = []
    out.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out / f"{dist}-{tag}.whl", "w") as wheel:
        for name, data in sorted(files.items()):
            digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")
            records.append(f"{name},sha256={digest},{len(data)}")
            wheel.writestr(zipfile.ZipInfo(name), data, zipfile.ZIP_DEFLATED)
        records.append(info + "/RECORD,,")
        # A fixed date like the other entries, so the same sources give the same wheel.
        wheel.writestr(zipfile.ZipInfo(info + "/RECORD"), "\n".join(records) + "\n", zipfile.ZIP_DEFLATED)


def build(root):
    for url, digest in [
        ("https://files.pythonhosted.org/packages/ce/a4/9cc30690a394a8305e8be4c9036aa16d0dfddadd09079860b582f562496d/pillow-13.0.0.tar.gz",
         "cdcd1ba258178f7356d74170c9a81ba4eab6a5d55748bc402a5a2a6fe6be3510"),
        ("https://github.com/libjpeg-turbo/libjpeg-turbo/releases/download/3.2.1/libjpeg-turbo-3.2.1.tar.gz",
         "c27ad72a68da151177929aa969ae773a2da5ac2af9ce946079314fdac8cece7f"),
    ]:
        with tarfile.open(fetch(url, digest)) as archive:
            archive.extractall(root, filter="data")
    jpeg = root / "libjpeg-turbo-3.2.1"
    src = root / "pillow-13.0.0/src"
    patch = HERE.parents[1] / "web-app/pillow-imagemath.patch"
    subprocess.run(["patch", "-F0", "-p1", "-i", patch], cwd=src.parent, check=True)
    # Read the pinned source manifest without running setup.py on the host.
    manifest = ast.parse((src.parent / "setup.py").read_text())
    groups = {n.targets[0].id: ast.literal_eval(n.value) for n in manifest.body
              if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name)
              and n.targets[0].id in ("_IMAGING", "_LIB_IMAGING")}
    core = [src / (name + ".c") for name in groups["_IMAGING"]]
    core.extend(src / "libImaging" / (name + ".c") for name in groups["_LIB_IMAGING"])
    for abi, (arch, digest) in ABIS.items():
        dest = root / abi
        with zipfile.ZipFile(fetch(f"https://repo.maven.apache.org/maven2/com/chaquo/python/target/{TARGET}/target-{TARGET}-{abi}.zip", digest)) as z:
            z.extractall(dest)
        lib = dest / "jpeg"
        # The temporary folder's name must not end up in the libraries.
        prefix = f"-ffile-prefix-map={root}=."
        subprocess.run(["cmake", "-S", jpeg, "-B", lib, f"-DCMAKE_TOOLCHAIN_FILE={NDK}/build/cmake/android.toolchain.cmake",
                        f"-DANDROID_ABI={abi}", "-DANDROID_PLATFORM=android-24", "-DCMAKE_POSITION_INDEPENDENT_CODE=ON",
                        "-DCMAKE_BUILD_TYPE=Release", f"-DCMAKE_C_FLAGS={prefix}", f"-DCMAKE_ASM_FLAGS={prefix}",
                        # NEON on phones. On x86_64 it needs NASM; the emulator build goes without.
                        f"-DWITH_SIMD={'ON' if arch == 'aarch64' else 'OFF'}", "-DREQUIRE_SIMD="
                        + ("ON" if arch == "aarch64" else "OFF"), "-DENABLE_SHARED=OFF", "-DWITH_TURBOJPEG=OFF",
                        "-DWITH_TOOLS=OFF", "-DWITH_TESTS=OFF"], check=True)
        subprocess.run(["cmake", "--build", lib, "-j4", "--target", "jpeg-static"], check=True)
        extensions = []
        for mod in ("_imaging", "_imagingmath", "_imagingmorph"):
            so = dest / (mod + ".so")
            subprocess.run([CC, f"--target={arch}-linux-android24", *CFLAGS, prefix, "-fPIC", "-shared", "-s",
                            "-Wl,-z,max-page-size=16384", "-Wl,--no-undefined", "-DHAVE_LIBJPEG", "-DHAVE_LIBZ",
                            '-DPILLOW_VERSION="13.0.0"', f"-I{dest}/include/python3.13", f"-I{jpeg}/src", f"-I{lib}",
                            f"-I{src}/libImaging", src / (mod + ".c"), src / "libImaging/Mode.c", *(core if mod == "_imaging" else []),
                            lib / "libjpeg.a", dest / f"jniLibs/{abi}/libpython3.13.so", "-lz", "-lm", "-o", so], check=True)
            extensions.append(so)
        pack(src, HERE / "wheels/dist", abi, extensions)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        build(Path(tmp))
