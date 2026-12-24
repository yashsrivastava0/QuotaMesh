# PyInstaller recipe for the Windows app. Build it with packaging/windows/build.ps1.
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules
from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo,
    StringFileInfo,
    StringStruct,
    StringTable,
    VarFileInfo,
    VarStruct,
    VSVersionInfo,
)

from quotamesh import __version__

HERE = Path(SPECPATH)
ICON = str(HERE / "QuotaMesh.ico")
PARTS = HERE.parents[1] / "build" / "window"  # filled by build.ps1

numbers = tuple(int(part) for part in __version__.split(".")[:3]) + (0,)
about = {
    "CompanyName": "Yash Srivastava",
    "FileDescription": "QuotaMesh",
    "FileVersion": __version__,
    "LegalCopyright": "MIT License",
    "ProductName": "QuotaMesh",
    "ProductVersion": __version__,
}
version = VSVersionInfo(
    ffi=FixedFileInfo(filevers=numbers, prodvers=numbers),
    kids=[
        StringFileInfo([StringTable("040904B0", [StringStruct(*pair) for pair in about.items()])]),
        VarFileInfo([VarStruct("Translation", [1033, 1200])]),
    ],
)

shared = {
    "hiddenimports": collect_submodules("quotamesh", filter=lambda name: name != "quotamesh.macos")
    + ["keyring.backends.Windows"],
    "excludes": ["tkinter", "PIL", "pytest", "playwright"],
}
app = Analysis(
    [str(HERE / "launcher.py")],
    datas=collect_data_files("quotamesh") + [(str(PARTS), "window"), (ICON, "window")],
    **shared,
)
commands = Analysis([str(HERE / "commands.py")], datas=[], **shared)


def program(analysis, name, console):
    return EXE(
        PYZ(analysis.pure),
        analysis.scripts,
        exclude_binaries=True,
        name=name,
        console=console,
        icon=ICON,
        version=version,
        upx=False,
    )


COLLECT(
    program(app, "QuotaMesh", False),
    program(commands, "quotamesh-cli", True),
    app.binaries,
    app.datas,
    commands.binaries,
    commands.datas,
    name="QuotaMesh",
    upx=False,
)
