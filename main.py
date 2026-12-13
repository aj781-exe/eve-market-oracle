import sys
from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QFont

from src.config import BUNDLED_SDE_DB_PATH, DATA_DIR
from src.database import MarketDatabase
from src.sde_manager import build_seed_database
from src.ui.main_window import MainWindow


def main() -> None:
    if "--build-sde" in sys.argv:
        count = build_seed_database(BUNDLED_SDE_DB_PATH)
        print(f"Built embedded SDE database at {BUNDLED_SDE_DB_PATH} with {count:,} items.")
        return

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    db = MarketDatabase(DATA_DIR / "market_oracle.db")
    db.initialize()

    app = QApplication(sys.argv)
    app.setApplicationName("EVE Market Oracle")
    app.setOrganizationName("NewEdenOpenSource")
    app.setFont(QFont("Segoe UI", 10))

    window = MainWindow(db)
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()