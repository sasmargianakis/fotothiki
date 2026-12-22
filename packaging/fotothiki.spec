# PyInstaller build description shared by Linux, macOS and Windows.
#   pyinstaller --noconfirm packaging/fotothiki.spec
# Produces dist/fotothiki/ (a self-contained folder) and, on macOS, "dist/Fotothiki.app".
# On Windows the folder holds fotothiki.exe; packaging/windows/build.ps1 wraps it in the installer.
import re
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

root = Path(SPECPATH).parent
# the version lives in one place: src/fotothiki/__init__.py
version = re.search(r'__version__\s*=\s*"([^"]+)"', (root / "src" / "fotothiki" / "__init__.py").read_text()).group(1)
icon = str(root / "src" / "fotothiki" / "data" / "icon.png")

# The face models travel inside the bundle (the wheel does not carry them; scripts/fetch_models.py puts them here).
models = root / "src" / "fotothiki" / "data" / "models"
if len(list(models.glob("*.onnx"))) < 2:
    raise SystemExit(f"The face models are missing from {models}: run python3 scripts/fetch_models.py first.")

win_extra = {}
if sys.platform == "win32":
    from PyInstaller.utils.win32.versioninfo import (
        FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo, VarStruct, VSVersionInfo,
    )
    nums = [int(n) for n in re.findall(r"\d+", version)[:4]]
    nums += [0] * (4 - len(nums))
    tup = tuple(nums)
    dotted = ".".join(map(str, tup))
    win_extra = dict(
        icon=str(root / "packaging" / "windows" / "fotothiki.ico"),
        manifest=str(root / "packaging" / "windows" / "fotothiki.manifest"),
        upx=False,
        version=VSVersionInfo(
            ffi=FixedFileInfo(filevers=tup, prodvers=tup, mask=0x3F, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0),
            kids=[
                StringFileInfo([StringTable("040904B0", [
                    StringStruct("CompanyName", "Fotothiki"),
                    StringStruct("FileDescription", "Fotothiki"),
                    StringStruct("FileVersion", dotted),
                    StringStruct("InternalName", "fotothiki"),
                    StringStruct("OriginalFilename", "fotothiki.exe"),
                    StringStruct("ProductName", "Fotothiki"),
                    StringStruct("ProductVersion", version),
                ])]),
                VarFileInfo([VarStruct("Translation", [0x0409, 1200])]),
            ],
        ),
    )

a = Analysis(
    [str(root / "packaging" / "entry.py")],
    pathex=[str(root / "src")],
    binaries=collect_dynamic_libs("rawpy") + collect_dynamic_libs("onnxruntime"),
    datas=collect_data_files("fotothiki") + collect_data_files("qtawesome")
    + [(str(models), "fotothiki/data/models")],
    excludes=["tkinter", "pytest", "PyInstaller"],
)
# QtAwesome: keep the Phosphor font only (the one family the app uses, see src/fotothiki/ui/icons.py).
a.datas = [d for d in a.datas
           if "qtawesome/fonts/" not in d[0].replace("\\", "/") or Path(d[0]).name.startswith("phosphor")]
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    exclude_binaries=True,
    name="fotothiki",
    console=False,
    # Windows brings its own icon with its manifest and version resource, and no UPX
    **({"icon": icon if sys.platform == "darwin" else None} | win_extra),
)
bundle = COLLECT(exe, a.binaries, a.datas, name="fotothiki", **({"upx": False} if sys.platform == "win32" else {}))

if sys.platform == "darwin":
    # The bundled Python (from Homebrew) is built for one macOS version and will not load on an older one,
    # so the app asks for the same version: macOS then says it needs a newer system instead of crashing.
    import sysconfig
    min_macos = str(sysconfig.get_config_var("MACOSX_DEPLOYMENT_TARGET") or "27.0")
    min_macos = min_macos if "." in min_macos else min_macos + ".0"
    app = BUNDLE(
        bundle,
        name="Fotothiki.app",
        icon=icon,
        bundle_identifier="uk.co.guru-host.fotothiki",
        info_plist={
            "CFBundleShortVersionString": version,
            "CFBundleVersion": version,
            "NSHighResolutionCapable": True,
            "LSMinimumSystemVersion": min_macos,
        },
    )
