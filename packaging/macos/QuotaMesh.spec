# PyInstaller recipe for QuotaMesh.app. Build it with packaging/macos/build.sh.
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

from quotamesh import __version__
from quotamesh.autostart import BUNDLE_ID

HERE = Path(SPECPATH)
SHARE_FILE = f"{BUNDLE_ID}.share"  # The type of a .qms file
FOLDERS = "QuotaMesh finds the API keys in your projects by reading their .env files."

analysis = Analysis(
    [str(HERE / "launcher.py")],
    datas=collect_data_files("quotamesh"),
    hiddenimports=collect_submodules("quotamesh") + ["keyring.backends.macOS"],
    excludes=["tkinter", "PIL", "pytest", "playwright"],
)
program = EXE(
    PYZ(analysis.pure),
    analysis.scripts,
    exclude_binaries=True,
    name="QuotaMesh",
    console=False,
    upx=False,
)
BUNDLE(
    COLLECT(program, analysis.binaries, analysis.datas, name="QuotaMesh", upx=False),
    name="QuotaMesh.app",
    icon=str(HERE / "QuotaMesh.icns"),
    bundle_identifier=BUNDLE_ID,
    version=__version__,
    info_plist={
        "CFBundleDisplayName": "QuotaMesh",
        "CFBundleVersion": __version__,
        "LSApplicationCategoryType": "public.app-category.developer-tools",
        "LSMinimumSystemVersion": "12.0",
        "NSHighResolutionCapable": True,
        "NSHumanReadableCopyright": "MIT License",
        # Double-clicking a .qms share file, or accepting one from AirDrop, opens it in this app.
        "UTExportedTypeDeclarations": [
            {
                "UTTypeIdentifier": SHARE_FILE,
                "UTTypeDescription": "QuotaMesh share file",
                "UTTypeConformsTo": ["public.data"],
                "UTTypeTagSpecification": {"public.filename-extension": ["qms"]},
            }
        ],
        "CFBundleDocumentTypes": [
            {
                "CFBundleTypeName": "QuotaMesh share file",
                "CFBundleTypeRole": "Viewer",
                "LSHandlerRank": "Owner",
                "LSItemContentTypes": [SHARE_FILE],
            }
        ],
        # The window only ever loads this app's own address, 127.0.0.1.
        "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},
        # Asked for by macOS 15 and later when sharing with another device is turned on.
        "NSLocalNetworkUsageDescription": "QuotaMesh shares your keys with your own computers "
        "and phone on this network, when you turn that on.",
        "NSDesktopFolderUsageDescription": FOLDERS,
        "NSDocumentsFolderUsageDescription": FOLDERS,
        "NSDownloadsFolderUsageDescription": FOLDERS,
        "NSRemovableVolumesUsageDescription": FOLDERS,
        "NSNetworkVolumesUsageDescription": FOLDERS,
    },
)
