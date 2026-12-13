import sys
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication

from src.config import APP_ICON_PATH, BUNDLED_SDE_DB_PATH, DATA_DIR
from src.database import MarketDatabase
from src.sde_manager import build_seed_database


def main() -> None:
    if "--build-sde" in sys.argv:
        count = build_seed_database(BUNDLED_SDE_DB_PATH)
        print(f"Built embedded SDE database at {BUNDLED_SDE_DB_PATH} with {count:,} items.")
        return

    from src.ui.icon_factory import build_app_icon
    from src.ui.main_window import MainWindow

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    db = MarketDatabase(DATA_DIR / "market_oracle.db")
    db.initialize()

    app = QApplication(sys.argv)
    app.setApplicationName("EVE Market Oracle")
    app.setOrganizationName("NewEdenOpenSource")
    app.setFont(QFont("Segoe UI", 10))
    app.setWindowIcon(build_app_icon(APP_ICON_PATH))

    window = MainWindow(db)
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()