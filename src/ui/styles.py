THEME_PALETTES: dict[str, dict[str, str]] = {
    "Dark": {
        "positive": "#34d399",
        "negative": "#f87171",
        "warning": "#fbbf24",
        "accent": "#38bdf8",
        "muted": "#94a3b8",
        "chart_bg": "#0b1017",
        "chart_grid": "#1e293b",
        "chart_text": "#64748b",
        "chart_price": "#38bdf8",
        "chart_sma": "#f59e0b",
    },
    "Light": {
        "positive": "#059669",
        "negative": "#dc2626",
        "warning": "#d97706",
        "accent": "#0284c7",
        "muted": "#475569",
        "chart_bg": "#f8fafc",
        "chart_grid": "#e2e8f0",
        "chart_text": "#475569",
        "chart_price": "#0284c7",
        "chart_sma": "#d97706",
    },
}

DARK_STYLESHEET = """
QMainWindow, QDialog {
    background-color: #0e131a;
    color: #e2e8f0;
}

QWidget {
    color: #e2e8f0;
    font-family: "Segoe UI", "Inter", sans-serif;
    font-size: 10pt;
}

QFrame#TopBar, QFrame#SearchBar {
    background-color: #141b24;
    border-bottom: 1px solid #263242;
}

QFrame#KpiCard, QGroupBox {
    background-color: #151d28;
    border: 1px solid #263242;
    border-radius: 6px;
}

QGroupBox {
    margin-top: 10px;
    padding-top: 14px;
    font-weight: 600;
}

QGroupBox::title {
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 6px;
    color: #38bdf8;
}

QLabel#KpiTitle {
    color: #8fa3bf;
    font-size: 8.5pt;
    font-weight: 600;
    text-transform: uppercase;
}

QLabel#KpiValue {
    color: #38bdf8;
    font-size: 13pt;
    font-weight: 700;
}

QTabWidget::pane {
    border: 1px solid #263242;
    background-color: #111720;
    border-radius: 4px;
}

QTabBar::tab {
    background-color: #161f2b;
    color: #94a3b8;
    padding: 8px 15px;
    border: 1px solid #263242;
    border-bottom: none;
    border-top-left-radius: 5px;
    border-top-right-radius: 5px;
    margin-right: 3px;
    font-weight: 600;
}

QTabBar::tab:selected {
    background-color: #1e293b;
    color: #38bdf8;
    border-bottom: 2px solid #38bdf8;
}

QTabBar::tab:hover:!selected {
    background-color: #1a2433;
    color: #e2e8f0;
}

QTableView {
    background-color: #0f151d;
    alternate-background-color: #131b26;
    gridline-color: #1f2a38;
    selection-background-color: #1d4ed8;
    selection-color: #ffffff;
    border: none;
    font-family: "Consolas", "JetBrains Mono", "Segoe UI", monospace;
    font-size: 9.5pt;
}

QHeaderView::section {
    background-color: #182230;
    color: #cbd5e1;
    padding: 7px 8px;
    border: none;
    border-right: 1px solid #263242;
    border-bottom: 1px solid #334155;
    font-weight: 700;
    font-size: 9pt;
}

QHeaderView::section:hover {
    background-color: #223044;
    color: #38bdf8;
}

QLineEdit, QComboBox, QDoubleSpinBox, QSpinBox, QTextBrowser {
    background-color: #182230;
    border: 1px solid #2e3d52;
    border-radius: 4px;
    padding: 5px 8px;
    color: #f1f5f9;
}

QSpinBox::up-button, QSpinBox::down-button,
QDoubleSpinBox::up-button, QDoubleSpinBox::down-button {
    width: 0px;
    height: 0px;
    border: none;
    background: transparent;
}

QLineEdit:focus, QComboBox:focus, QDoubleSpinBox:focus, QSpinBox:focus {
    border: 1px solid #38bdf8;
}

QPushButton {
    background-color: #1e293b;
    border: 1px solid #334155;
    border-radius: 4px;
    padding: 6px 14px;
    font-weight: 600;
    color: #e2e8f0;
    letter-spacing: 0.3px;
}

QPushButton:hover {
    background-color: #28364d;
    border-color: #475569;
}

QPushButton#CogButton {
    background-color: #182230;
    border: 1px solid #334155;
    border-radius: 5px;
    font-size: 14pt;
    padding: 2px 9px;
    color: #94a3b8;
}

QPushButton#CogButton:hover, QPushButton#CogButton:checked {
    background-color: #1e293b;
    border-color: #38bdf8;
    color: #38bdf8;
}

QPushButton#PrimaryButton {
    background-color: #0284c7;
    border: 1px solid #0369a1;
    color: #ffffff;
    padding: 7px 18px;
    font-weight: 700;
    letter-spacing: 0.6px;
}

QPushButton#PrimaryButton:hover {
    background-color: #0369a1;
}

QPushButton#PrimaryButton:disabled {
    background-color: #1e293b;
    color: #64748b;
}

QStatusBar {
    background-color: #141b24;
    color: #94a3b8;
    border-top: 1px solid #263242;
}
"""

LIGHT_STYLESHEET = """
QMainWindow, QDialog {
    background-color: #f1f5f9;
    color: #0f172a;
}

QWidget {
    color: #0f172a;
    font-family: "Segoe UI", "Inter", sans-serif;
    font-size: 10pt;
}

QFrame#TopBar, QFrame#SearchBar {
    background-color: #ffffff;
    border-bottom: 1px solid #cbd5e1;
}

QFrame#KpiCard, QGroupBox {
    background-color: #ffffff;
    border: 1px solid #cbd5e1;
    border-radius: 6px;
}

QGroupBox {
    margin-top: 10px;
    padding-top: 14px;
    font-weight: 600;
}

QGroupBox::title {
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 6px;
    color: #0284c7;
}

QLabel#KpiTitle {
    color: #475569;
    font-size: 8.5pt;
    font-weight: 600;
    text-transform: uppercase;
}

QLabel#KpiValue {
    color: #0284c7;
    font-size: 13pt;
    font-weight: 700;
}

QTabWidget::pane {
    border: 1px solid #cbd5e1;
    background-color: #ffffff;
    border-radius: 4px;
}

QTabBar::tab {
    background-color: #e2e8f0;
    color: #475569;
    padding: 8px 15px;
    border: 1px solid #cbd5e1;
    border-bottom: none;
    border-top-left-radius: 5px;
    border-top-right-radius: 5px;
    margin-right: 3px;
    font-weight: 600;
}

QTabBar::tab:selected {
    background-color: #ffffff;
    color: #0284c7;
    border-bottom: 2px solid #0284c7;
}

QTabBar::tab:hover:!selected {
    background-color: #f8fafc;
    color: #0f172a;
}

QTableView {
    background-color: #ffffff;
    alternate-background-color: #f8fafc;
    gridline-color: #e2e8f0;
    selection-background-color: #0284c7;
    selection-color: #ffffff;
    border: none;
    font-family: "Consolas", "JetBrains Mono", "Segoe UI", monospace;
    font-size: 9.5pt;
}

QHeaderView::section {
    background-color: #f1f5f9;
    color: #1e293b;
    padding: 7px 8px;
    border: none;
    border-right: 1px solid #cbd5e1;
    border-bottom: 1px solid #94a3b8;
    font-weight: 700;
    font-size: 9pt;
}

QHeaderView::section:hover {
    background-color: #e2e8f0;
    color: #0284c7;
}

QLineEdit, QComboBox, QDoubleSpinBox, QSpinBox, QTextBrowser {
    background-color: #ffffff;
    border: 1px solid #cbd5e1;
    border-radius: 4px;
    padding: 5px 8px;
    color: #0f172a;
}

QSpinBox::up-button, QSpinBox::down-button,
QDoubleSpinBox::up-button, QDoubleSpinBox::down-button {
    width: 0px;
    height: 0px;
    border: none;
    background: transparent;
}

QLineEdit:focus, QComboBox:focus, QDoubleSpinBox:focus, QSpinBox:focus {
    border: 1px solid #0284c7;
}

QPushButton {
    background-color: #f8fafc;
    border: 1px solid #cbd5e1;
    border-radius: 4px;
    padding: 6px 14px;
    font-weight: 600;
    color: #0f172a;
    letter-spacing: 0.3px;
}

QPushButton:hover {
    background-color: #e2e8f0;
}

QPushButton#CogButton {
    background-color: #f1f5f9;
    border: 1px solid #cbd5e1;
    border-radius: 5px;
    font-size: 14pt;
    padding: 2px 9px;
    color: #475569;
}

QPushButton#CogButton:hover, QPushButton#CogButton:checked {
    background-color: #e0f2fe;
    border-color: #0284c7;
    color: #0284c7;
}

QPushButton#PrimaryButton {
    background-color: #0284c7;
    border: 1px solid #0369a1;
    color: #ffffff;
    padding: 7px 18px;
    font-weight: 700;
    letter-spacing: 0.6px;
}

QPushButton#PrimaryButton:hover {
    background-color: #0369a1;
}

QPushButton#PrimaryButton:disabled {
    background-color: #cbd5e1;
    color: #64748b;
}

QStatusBar {
    background-color: #ffffff;
    color: #475569;
    border-top: 1px solid #cbd5e1;
}
"""