"""Desktop colors and readable widget defaults."""
STYLESHEET = """
QWidget { color: #dce5e9; font-family: 'Segoe UI', 'Microsoft YaHei UI'; font-size: 13px; }
QMainWindow, QDialog { background: #1b2229; }
QMenuBar { background: #202932; border-bottom: 1px solid #35414c; padding: 5px; }
QMenuBar::item { padding: 6px 12px; background: transparent; }
QMenuBar::item:selected { background: #35434f; border-radius: 4px; }
QMenu { background: #27323b; border: 1px solid #485865; padding: 5px; }
QMenu::item { padding: 8px 30px 8px 15px; }
QMenu::item:selected { background: #3e5b52; }
QFrame#Panel { background: #232d36; border: 1px solid #35434f; border-radius: 9px; }
QFrame#Header { background: #202932; border-bottom: 1px solid #35434f; }
QLabel#Title { font-size: 21px; font-weight: 600; color: #eef5f5; }
QLabel#Section { font-size: 12px; font-weight: 600; color: #a3b6c3; margin-top: 5px; }
QWidget#DockSections { background: #232d36; border-radius: 7px; }
QFrame#WorkspaceSection { border-bottom: 1px solid #35434f; }
QFrame#WorkspaceSection QLabel#Section { margin-top: 0; font-size: 13px; }
QToolButton#SectionToggle, QToolButton#SectionLocation { padding: 2px 5px; background: #283642; border-color: #374955; }
QToolButton#SectionToggle:hover, QToolButton#SectionLocation:hover { background: #3b5060; }
QToolButton#SectionLocation::menu-indicator { image: none; width: 0; }
QLabel#WorkspaceDragHint { color: #ddf7eb; background: #37584d; border: 1px solid #7fb196; border-radius: 4px; padding: 6px 9px; }
QLabel#Muted { color: #92a7b5; font-size: 12px; }
QLabel#Accent { color: #8ad6b0; font-weight: 600; }
QPushButton, QToolButton { background: #303e49; border: 1px solid #455764; border-radius: 5px; padding: 7px 10px; }
QPushButton:hover, QToolButton:hover { background: #3c505b; border-color: #7e9caa; }
QPushButton:pressed, QToolButton:pressed { background: #47655e; }
QPushButton:checked, QToolButton:checked { background: #305b4a; border-color: #89d5ad; color: #c3f0d9; }
QPushButton:disabled, QToolButton:disabled { color: #71828e; background: #29323a; border-color: #35414c; }
QPushButton#Primary { background: #6ab38c; border-color: #8dd2aa; color: #101f19; font-weight: 600; }
QPushButton#Primary:hover { background: #87cea7; }
QPushButton#Primary:disabled { background: #3c574c; color: #899f92; border-color: #51685a; }
QPushButton#Danger { color: #efb4a5; }
QLineEdit, QSpinBox, QComboBox { background: #18212a; border: 1px solid #42535e; border-radius: 5px; padding: 7px; selection-background-color: #446a59; }
QLineEdit:focus, QSpinBox:focus, QComboBox:focus { border-color: #8ad6b0; }
QComboBox::drop-down { border: none; width: 22px; }
QComboBox QAbstractItemView { background: #273540; selection-background-color: #3a6651; border: 1px solid #526b77; }
QListWidget { background: #1b252e; border: 1px solid #354650; border-radius: 6px; outline: none; }
QListWidget::item { border-bottom: 1px solid #2e3c46; padding: 5px 4px; }
QListWidget::item:selected { background: #315447; color: #e3f8eb; }
QListWidget::item:hover { background: #2b3c45; }
QListWidget#ProjectGallery { background: #202a32; padding: 9px; }
QListWidget#ProjectGallery::item { background: #26333d; border: 1px solid #3d4e59; border-radius: 8px; padding: 8px; }
QListWidget#ProjectGallery::item:hover { border-color: #6d8c9c; }
QListWidget#ProjectGallery::item:selected { background: #305347; border-color: #82c6a4; }
QListWidget#RecentProjects::item { padding: 9px 7px; }
QScrollArea { border: none; background: transparent; }
QScrollBar:vertical { width: 9px; background: #1d2730; margin: 0; }
QScrollBar::handle:vertical { background: #526775; min-height: 30px; border-radius: 4px; }
QScrollBar:horizontal { height: 9px; background: #1d2730; margin: 0; }
QScrollBar::handle:horizontal { background: #526775; min-width: 30px; border-radius: 4px; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QSlider::groove:horizontal { background: #17222b; height: 5px; border-radius: 2px; }
QSlider::sub-page:horizontal { background: #6aaf8b; border-radius: 2px; }
QSlider::handle:horizontal { background: #b9dfcb; width: 13px; margin: -5px 0; border-radius: 6px; }
QCheckBox { spacing: 7px; padding: 3px 0; }
QCheckBox::indicator { width: 15px; height: 15px; background: #17232c; border: 1px solid #597281; border-radius: 3px; }
QCheckBox::indicator:checked { background: #77bd98; border: 2px solid #d1f1df; }
QTabWidget::pane { border: 1px solid #394b57; border-radius: 6px; padding: 8px; }
QTabBar::tab { background: #293640; padding: 10px 18px; margin-right: 4px; border-top-left-radius: 5px; border-top-right-radius: 5px; }
QTabBar::tab:selected { background: #3a574c; color: #bfead2; }
QTabWidget#TextureTabs::pane { padding: 4px; }
QTabWidget#TextureTabs QTabBar::tab { padding: 10px 10px; }
QStatusBar { background: #172129; border-top: 1px solid #35434f; color: #a7bdca; }
QProgressBar { border: 1px solid #405760; border-radius: 4px; text-align: center; background: #17242b; min-height: 18px; }
QProgressBar::chunk { background: #437a5d; border-radius: 3px; }
QSplitter::handle { background: #1b2229; }
QSplitter#WorkspaceDivider::handle { background: #27323b; border-radius: 3px; }
QSplitter#WorkspaceDivider::handle:hover { background: #668d80; }
QToolTip { background: #364752; color: #edf5f7; border: 1px solid #718c9b; padding: 6px; }
"""
