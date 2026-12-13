from pathlib import Path
import shutil
import subprocess
import sys
import sysconfig

ROOT = Path(__file__).resolve().parent.parent
DIST_DIR = ROOT / "dist"
BUILD_DIR = ROOT / "build"
ASSETS_DIR = ROOT / "assets"
SEED_DB = ASSETS_DIR / "sde_seed.db"
ICON_FILE = ASSETS_DIR / "app_icon.ico"


def main() -> None:
    if DIST_DIR.exists():
        shutil.rmtree(DIST_DIR)
    if BUILD_DIR.exists():
        shutil.rmtree(BUILD_DIR)

    print("Building embedded SDE item database (assets/sde_seed.db)...")
    subprocess.run([sys.executable, str(ROOT / "main.py"), "--build-sde"], cwd=ROOT, check=True)

    print("Generating blue upward chart application icon (assets/app_icon.ico)...")
    icon_gen_code = (
        "import sys; from pathlib import Path; "
        "from PySide6.QtWidgets import QApplication; "
        "from src.ui.icon_factory import build_app_icon; "
        "app = QApplication(sys.argv); "
        f"build_app_icon(Path(r'{ICON_FILE}'))"
    )
    subprocess.run([sys.executable, "-c", icon_gen_code], cwd=ROOT, check=True)

    py_dll_name = f"python{sys.version_info.major}{sys.version_info.minor}.dll"
    candidate_dirs = [
        Path(sys.base_prefix),
        Path(sysconfig.get_config_var("BINDIR") or ""),
        Path(sys.executable).resolve().parent,
    ]
    extra_binaries: list[str] = []
    for d in candidate_dirs:
        dll_path = d / py_dll_name
        if dll_path.exists():
            extra_binaries = ["--add-binary", f"{dll_path};."]
            break

    icon_args = ["--icon", str(ICON_FILE), "--add-data", f"{ICON_FILE};assets"] if ICON_FILE.exists() else []

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--windowed",
        "--name",
        "EVEMarketOracle",
        "--paths",
        str(ROOT),
        "--add-data",
        f"{SEED_DB};assets",
        *icon_args,
        *extra_binaries,
        "--collect-submodules",
        "PySide6",
        "--hidden-import",
        "sqlite3",
        "--hidden-import",
        "bs4",
        "--hidden-import",
        "httpx",
        str(ROOT / "main.py"),
    ]

    print("Running PyInstaller:", " ".join(cmd))
    subprocess.run(cmd, cwd=ROOT, check=True)

    if BUILD_DIR.exists():
        shutil.rmtree(BUILD_DIR)

    print(f"\nBuild complete! Run: {DIST_DIR / 'EVEMarketOracle' / 'EVEMarketOracle.exe'}")


if __name__ == "__main__":
    main()