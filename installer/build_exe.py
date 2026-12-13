from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent
DIST_DIR = ROOT / "dist"
BUILD_DIR = ROOT / "build"
ASSETS_DIR = ROOT / "assets"
SEED_DB = ASSETS_DIR / "sde_seed.db"


def main() -> None:
    if DIST_DIR.exists():
        shutil.rmtree(DIST_DIR)
    if BUILD_DIR.exists():
        shutil.rmtree(BUILD_DIR)

    # Pre-populate the built-in SDE database so the packaged .exe ships with all EVE item names
    print("Building embedded SDE item database (assets/sde_seed.db)...")
    subprocess.run([sys.executable, str(ROOT / "main.py"), "--build-sde"], cwd=ROOT, check=True)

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
    print(f"\nBuild complete! Executable located at: {DIST_DIR / 'EVEMarketOracle' / 'EVEMarketOracle.exe'}")


if __name__ == "__main__":
    main()