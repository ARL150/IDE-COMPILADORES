# ui/main_window.py
import functools
import os
import re
import sys

from PyQt6.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QSplitter,
    QTabWidget, QPlainTextEdit, QTableWidget, QTableWidgetItem,
    QHeaderView, QLabel, QFileDialog, QDialog, QInputDialog,
    QMessageBox, QToolBar, QTextEdit, QSizePolicy, QFrame,
    QPushButton, QScrollArea, QGridLayout, QListWidget,
    QListWidgetItem, QLineEdit, QTextBrowser,
)
from PyQt6.QtGui import (
    QAction, QKeySequence, QIcon, QFont, QColor,
    QTextCursor, QTextFormat,
)
from PyQt6.QtCore import Qt, QSettings, QTimer, QSize

from ui.editor import CodeEditor
from ui.syntax_tree import SyntaxTreeWidget
from ui.console import (
    CompilerConsole, ErrorTerminal, SyntaxTerminal, TokenTerminal,
    SymbolTableTerminal, SemanticErrorTerminal,
)
from ui.semantic_tree_view import SemanticTreePanel
from ui.themes import ThemeManager
from ui.welcome import WelcomeWidget
from compiler.lexer import tokenize
from compiler.parser import Parser, load_tokens_from_file
from compiler.semantic import SemanticAnalyzer
from compiler import semantic_report
from compiler.intermediate import IntermediateGenerator
from compiler.codegen import CodeGenerator
from compiler.tm_simulator import TMSimulator

_IN_VENV = sys.prefix != sys.base_prefix


def _guard(label):
    """
    Evita que una excepción interna (p. ej. RecursionError con expresiones
    anidadas miles de veces) tumbe el IDE: se informa en consola y en la barra.
    El wrapper recibe solo `self` porque Qt invoca los slots con `checked`.
    """
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(self):
            old = sys.getrecursionlimit()
            sys.setrecursionlimit(max(old, 20000))   # expresiones muy anidadas
            try:
                return fn(self)
            except Exception as ex:   # noqa: BLE001
                self._console.error(f"Error interno en {label}: {type(ex).__name__}: {ex}")
                self._set_status(f"● Error interno en {label}", "#f28b82")
            finally:
                sys.setrecursionlimit(old)
        return wrapper
    return deco

_TYPE_COLORS = {
    "MAIN":"#569cd6","IF":"#569cd6","THEN":"#569cd6","ELSE":"#569cd6","END":"#569cd6",
    "WHILE":"#569cd6","DO":"#569cd6","CIN":"#569cd6","COUT":"#569cd6",
    "INT":"#569cd6","FLOAT":"#569cd6","BOOL":"#569cd6","TRUE":"#569cd6","FALSE":"#569cd6",
    "ID":"#4ec9b0","NUMBER":"#b5cea8","REAL":"#b5cea8","STRING":"#ce9178",
    "PLUS":"#d4d4d4","MINUS":"#d4d4d4","MULT":"#d4d4d4","DIV":"#d4d4d4",
    "MOD":"#d4d4d4","POWER":"#d4d4d4","INCREMENT":"#d4d4d4","DECREMENT":"#d4d4d4",
    "AND":"#c586c0","OR":"#c586c0","NOT":"#c586c0","LT":"#c586c0","LE":"#c586c0",
    "GT":"#c586c0","GE":"#c586c0","EQ":"#c586c0","NE":"#c586c0","EQUAL":"#d7ba7d",
    "SHIFT_LEFT":"#d4d4d4","SHIFT_RIGHT":"#d4d4d4",
}

# Extensiones de código soportadas
_CODE_EXTS = (
    "Todos los archivos (*);;Código (*.c *.cpp *.h *.java *.py *.js *.ts *.cs *.go *.rs *.txt)"
    ";;C/C++ (*.c *.cpp *.h *.hpp)"
    ";;Python (*.py)"
    ";;Java (*.java)"
    ";;JavaScript/TS (*.js *.ts)"
    ";;Texto (*.txt)"
)
_SAVE_EXTS = (
    "Todos los archivos (*);;Texto (*.txt);;C (*.c);;C++ (*.cpp)"
    ";;Python (*.py);;Java (*.java);;JavaScript (*.js)"
    ";;TypeScript (*.ts);;C# (*.cs);;Go (*.go);;HTML (*.html)"
)


# ═══════════════════════════════════════════════════════════════
# FileBreadcrumb
# ═══════════════════════════════════════════════════════════════
class FileBreadcrumb(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("FileBreadcrumb")
        self.setFixedHeight(30)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 0, 14, 0)
        layout.setSpacing(4)

        self._dir  = QLabel(""); self._dir.setObjectName("BreadcrumbDir")
        self._sep  = QLabel("›"); self._sep.setObjectName("BreadcrumbSep"); self._sep.setVisible(False)
        self._file = QLabel("Sin título"); self._file.setObjectName("BreadcrumbFile")
        self._badge= QLabel(""); self._badge.setObjectName("BreadcrumbBadge"); self._badge.setVisible(False)

        layout.addWidget(self._dir)
        layout.addWidget(self._sep)
        layout.addWidget(self._file)
        layout.addStretch()
        layout.addWidget(self._badge)

    def update_path(self, file_path):
        if not file_path:
            self._dir.setText(""); self._sep.setVisible(False)
            self._file.setText("Sin título"); self._badge.setVisible(False)
            return
        folder = os.path.basename(os.path.dirname(os.path.abspath(file_path)))
        name   = os.path.basename(file_path)
        ext    = os.path.splitext(name)[1].lower()
        self._dir.setText(folder); self._sep.setVisible(True); self._file.setText(name)
        if ext == ".py":
            self._badge.setText("🐍 Python (venv)" if _IN_VENV else "🐍 Python")
            self._badge.setVisible(True)
        else:
            self._badge.setVisible(False)


# ═══════════════════════════════════════════════════════════════
# CommandPalette — paleta de comandos estilo VS Code (Ctrl+Shift+P)
# ═══════════════════════════════════════════════════════════════
class CommandPalette(QDialog):
    """
    Paleta de comandos flotante.
    Muestra todos los comandos disponibles con búsqueda en tiempo real.
    """

    def __init__(self, commands: list[tuple[str, str, callable]], parent=None):
        """
        commands: [(label, shortcut, callback), ...]
        """
        super().__init__(parent)
        self._commands = commands
        self._filtered = list(commands)

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint |
            Qt.WindowType.Dialog
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setMinimumWidth(580)
        self.setMaximumWidth(660)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self._container = QWidget()
        self._container.setObjectName("PaletteContainer")
        self._container.setStyleSheet("""
            QWidget#PaletteContainer {
                background: #1a1a1a;
                border: 1px solid #333;
                border-radius: 12px;
            }
        """)
        cl = QVBoxLayout(self._container)
        cl.setContentsMargins(0, 0, 0, 8)
        cl.setSpacing(0)

        # ── Fila superior: búsqueda + botón cerrar ──
        top_row = QWidget()
        top_row.setStyleSheet("background:transparent;")
        tr = QHBoxLayout(top_row)
        tr.setContentsMargins(0, 0, 0, 0)
        tr.setSpacing(0)

        self._search = QLineEdit()
        self._search.setPlaceholderText("Buscar comando…  (Esc para cerrar)")
        self._search.setStyleSheet("""
            QLineEdit {
                background: transparent;
                color: #d4d4d4;
                border: none;
                border-bottom: 1px solid #2d2d2d;
                padding: 14px 0 14px 20px;
                font-size: 13pt;
                font-family: 'SF Pro Text', 'Segoe UI', Arial, sans-serif;
            }
        """)
        self._search.textChanged.connect(self._filter)
        tr.addWidget(self._search, 1)

        # Botón ×
        close_btn = QPushButton("×")
        close_btn.setFixedSize(50, 50)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setStyleSheet("""
            QPushButton {
                background: transparent;
                color: #555;
                border: none;
                font-size: 18pt;
                font-weight: 300;
                padding-bottom: 2px;
            }
            QPushButton:hover { color: #fff; }
        """)
        close_btn.clicked.connect(self.reject)
        tr.addWidget(close_btn)

        cl.addWidget(top_row)

        # Lista de resultados
        self._list = QListWidget()
        self._list.setStyleSheet("""
            QListWidget {
                background: transparent;
                border: none;
                outline: none;
                padding: 4px 0;
            }
            QListWidget::item {
                padding: 9px 20px;
                color: #c0c0c0;
                font-size: 10pt;
                font-family: 'SF Pro Text', 'Segoe UI', Arial, sans-serif;
            }
            QListWidget::item:selected {
                background: #094771;
                color: #ffffff;
            }
            QListWidget::item:hover:!selected {
                background: #252525;
            }
        """)
        self._list.setMaximumHeight(360)
        self._list.itemActivated.connect(self._execute)
        cl.addWidget(self._list)

        # Pie: hint de teclas
        hint = QLabel("↑↓ navegar   ↵ ejecutar   Esc cerrar")
        hint.setStyleSheet(
            "color:#3a3a3a;font-size:8pt;padding:6px 20px 2px;"
            "background:transparent;"
        )
        cl.addWidget(hint)

        outer.addWidget(self._container)
        self._populate(commands)
        self._search.installEventFilter(self)

    def _populate(self, cmds):
        self._list.clear()
        for label, shortcut, _ in cmds:
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, label)
            display = f"  {label}"
            if shortcut:
                display = f"{display}   \t{shortcut}"
            item.setText(display)
            self._list.addItem(item)
        if self._list.count():
            self._list.setCurrentRow(0)

    def _filter(self, text: str):
        q = text.lower()
        self._filtered = [
            c for c in self._commands
            if q in c[0].lower()
        ] if q else list(self._commands)
        self._populate(self._filtered)

    def _execute(self, item):
        label = item.data(Qt.ItemDataRole.UserRole)
        for lbl, _, cb in self._filtered:
            if lbl == label:
                self.accept()
                cb()
                return
        self.reject()

    def eventFilter(self, obj, event):
        from PyQt6.QtCore import QEvent
        from PyQt6.QtGui import QKeyEvent
        if obj is self._search and event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if key == Qt.Key.Key_Down:
                row = min(self._list.currentRow() + 1, self._list.count() - 1)
                self._list.setCurrentRow(row)
                return True
            if key == Qt.Key.Key_Up:
                row = max(self._list.currentRow() - 1, 0)
                self._list.setCurrentRow(row)
                return True
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                item = self._list.currentItem()
                if item:
                    self._execute(item)
                return True
            if key == Qt.Key.Key_Escape:
                self.reject()
                return True
        return super().eventFilter(obj, event)

    def mousePressEvent(self, event):
        """Cierra al hacer clic en el área transparente fuera del contenedor."""
        if not self._container.geometry().contains(event.pos()):
            self.reject()
        else:
            super().mousePressEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        if self.parent():
            pg = self.parent().geometry()
            x  = pg.x() + (pg.width()  - self.width())  // 2
            y  = pg.y() + int(pg.height() * 0.15)
            self.move(x, y)
        self._search.setFocus()


# ═══════════════════════════════════════════════════════════════
# EmptyState
# ═══════════════════════════════════════════════════════════════
class EmptyState(QWidget):
    def __init__(self, icon="✦", title="Sin resultados",
                 subtitle="Ejecuta el análisis para ver resultados.", parent=None):
        super().__init__(parent)
        self.setObjectName("EmptyState")
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.setSpacing(0)
        for text, obj in [(icon,"EmptyIcon"),(title,"EmptyTitle"),(subtitle,"EmptySub")]:
            lbl = QLabel(text); lbl.setObjectName(obj)
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl.setWordWrap(True)
            layout.addWidget(lbl)


# ═══════════════════════════════════════════════════════════════
# Diálogo de entrada de datos (tema oscuro)
# ═══════════════════════════════════════════════════════════════
class _InputDialog(QDialog):
    _STYLE = """
        QDialog {
            background: #0d1117;
            border: 1px solid #30363d;
            border-radius: 8px;
        }
        QLabel#title {
            color: #e6edf3;
            font-size: 13pt;
            font-weight: 600;
        }
        QLabel#subtitle {
            color: #8b949e;
            font-size: 9pt;
        }
        QLabel#hint {
            color: #58a6ff;
            font-size: 8.5pt;
        }
        QLineEdit {
            background: #161b22;
            border: 1px solid #30363d;
            border-radius: 6px;
            color: #e6edf3;
            font-family: 'Consolas', 'Menlo', monospace;
            font-size: 11pt;
            padding: 8px 12px;
            selection-background-color: #1f6feb;
        }
        QLineEdit:focus {
            border: 1px solid #1f6feb;
        }
        QPushButton#btn_ok {
            background: #1f6feb;
            border: none;
            border-radius: 6px;
            color: #ffffff;
            font-size: 9pt;
            font-weight: 600;
            padding: 7px 22px;
        }
        QPushButton#btn_ok:hover  { background: #388bfd; }
        QPushButton#btn_ok:pressed { background: #1158c7; }
        QPushButton#btn_cancel {
            background: #21262d;
            border: 1px solid #30363d;
            border-radius: 6px;
            color: #c9d1d9;
            font-size: 9pt;
            padding: 7px 22px;
        }
        QPushButton#btn_cancel:hover  { background: #30363d; }
        QPushButton#btn_cancel:pressed { background: #161b22; }
        QFrame#separator {
            background: #21262d;
        }
        QPushButton#btn_quick {
            background: #161b22;
            border: 1px solid #30363d;
            border-radius: 5px;
            color: #8b949e;
            font-family: 'Consolas', 'Menlo', monospace;
            font-size: 9pt;
            padding: 4px 10px;
            min-width: 36px;
        }
        QPushButton#btn_quick:hover  { background: #21262d; color: #e6edf3; border-color: #58a6ff; }
        QPushButton#btn_quick:pressed { background: #0d1117; }
        QPushButton#btn_clear {
            background: transparent;
            border: 1px solid #30363d;
            border-radius: 5px;
            color: #f28b82;
            font-size: 9pt;
            padding: 4px 10px;
        }
        QPushButton#btn_clear:hover { border-color: #f28b82; color: #ff9492; }
        QLabel#quick_label {
            color: #484f58;
            font-size: 8pt;
        }
    """

    def __init__(self, parent, count: int, destinos: list):
        super().__init__(parent)
        self.setWindowTitle("Entradas")
        self.setModal(True)
        self.setFixedWidth(480)
        self.setStyleSheet(self._STYLE)
        self.setWindowFlags(
            Qt.WindowType.Dialog |
            Qt.WindowType.FramelessWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(14)

        # ── encabezado ──────────────────────────────────────────
        title = QLabel("⬡  Entradas del programa")
        title.setObjectName("title")
        root.addWidget(title)

        if destinos:
            vars_txt = ", ".join(destinos)
            sub = QLabel(f"Variables: {vars_txt}")
        else:
            sub = QLabel(f"El programa requiere {count} valor(es) de entrada.")
        sub.setObjectName("subtitle")
        sub.setWordWrap(True)
        root.addWidget(sub)

        # ── separador ───────────────────────────────────────────
        sep = QFrame()
        sep.setObjectName("separator")
        sep.setFixedHeight(1)
        root.addWidget(sep)

        # ── campo de texto ───────────────────────────────────────
        self._edit = QLineEdit()
        self._edit.setPlaceholderText("Ej: 10  o  3.14, 7, -2")
        self._edit.returnPressed.connect(self.accept)
        root.addWidget(self._edit)

        hint = QLabel("Separa con espacios o comas · reales con punto (1.5)")
        hint.setObjectName("hint")
        root.addWidget(hint)

        # ── contador de entradas ─────────────────────────────────
        self._count = count
        self._counter_lbl = QLabel(self._counter_text())
        self._counter_lbl.setObjectName("hint")
        self._edit.textChanged.connect(self._update_counter)
        root.addWidget(self._counter_lbl)

        # ── relleno rápido ───────────────────────────────────────
        quick_lbl = QLabel("Relleno rápido:")
        quick_lbl.setObjectName("quick_label")
        root.addWidget(quick_lbl)

        quick_row = QHBoxLayout()
        quick_row.setSpacing(6)
        for val in ("0", "1", "2", "3", "5", "10", "100", "1.5", "-1"):
            b = QPushButton(val)
            b.setObjectName("btn_quick")
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.clicked.connect(lambda checked, v=val: self._append(v))
            quick_row.addWidget(b)
        quick_row.addStretch()
        clr = QPushButton("✕ limpiar")
        clr.setObjectName("btn_clear")
        clr.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        clr.clicked.connect(self._edit.clear)
        quick_row.addWidget(clr)
        root.addLayout(quick_row)

        # ── separador ───────────────────────────────────────────
        sep2 = QFrame()
        sep2.setObjectName("separator")
        sep2.setFixedHeight(1)
        root.addWidget(sep2)

        # ── botones ──────────────────────────────────────────────
        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        btn_row.addStretch()

        btn_cancel = QPushButton("Cancelar")
        btn_cancel.setObjectName("btn_cancel")
        btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(btn_cancel)

        btn_ok = QPushButton("Ejecutar")
        btn_ok.setObjectName("btn_ok")
        btn_ok.setDefault(True)
        btn_ok.clicked.connect(self.accept)
        btn_row.addWidget(btn_ok)

        root.addLayout(btn_row)
        self._edit.setFocus()

    def _append(self, v: str):
        cur = self._edit.text().strip()
        self._edit.setText((cur + " " + v).strip())
        self._edit.setFocus()

    def _counter_text(self) -> str:
        cur = self._edit.text().strip() if hasattr(self, "_edit") else ""
        filled = len(re.split(r"[\s,;]+", cur)) if cur else 0
        n = self._count
        if filled < n:
            return f"Faltan {n - filled} de {n} valor{'es' if n != 1 else ''}"
        elif filled == n:
            return f"✓  {n} valor{'es' if n != 1 else ''} listo{'s' if n != 1 else ''}"
        else:
            return f"⚠  {filled} valores — el programa espera {n}"

    def _update_counter(self):
        self._counter_lbl.setText(self._counter_text())
        ok_color = "#56d364" if re.split(r"[\s,;]+", self._edit.text().strip() or "x").__len__() == self._count and self._edit.text().strip() else "#58a6ff"
        self._counter_lbl.setStyleSheet(f"color: {ok_color}; font-size: 8.5pt;")

    def value(self) -> str:
        return self._edit.text()


# ═══════════════════════════════════════════════════════════════
# MainWindow
# ═══════════════════════════════════════════════════════════════
class MainWindow(QMainWindow):

    def __init__(self):
        super().__init__()
        self._settings    = QSettings("IDECompilador", "Config_v5")
        self._closed_tabs = []
        self._run_action  = None
        self._recent_files= self._settings.value("recent_files", []) or []
        self._last_ast    = None
        self._last_sem    = None   # último SemanticAnalyzer (para exportar)
        self._last_sem_src = None  # nombre del archivo analizado
        # Estado de fases para indicadores
        self._phase_lex  = None   # None | "ok" | "err"
        self._phase_syn  = None
        self._phase_sem  = None

        self.setWindowTitle("IDE Compiladores")
        self.setMinimumSize(1050, 680)
        self.resize(1420, 900)
        self.setAcceptDrops(True)

        # Icono de la aplicación
        _icon_path = "icons/app_icon.svg"
        if os.path.exists(_icon_path):
            self.setWindowIcon(QIcon(_icon_path))

        self._build_central()
        self._build_toolbar()
        self._build_menu()
        self._build_statusbar()

        # Tab de bienvenida
        self._add_welcome_tab()

        theme = self._settings.value("theme", "dark_pro")
        ThemeManager.apply(theme)

        self._autosave = QTimer()
        self._autosave.timeout.connect(self._auto_save)
        self._autosave.start(5000)

        geom = self._settings.value("geometry")
        if geom:
            self.restoreGeometry(geom)

        self._console.welcome()
        self._result_tabs.setCurrentIndex(5)

    def _add_welcome_tab(self):
        ww = WelcomeWidget()
        ww.new_file.connect(self.new_file)
        ww.open_file.connect(self.open_file)
        ww.run_example.connect(self._load_example)
        idx = self._editor_tabs.addTab(ww, "Bienvenida")
        if os.path.exists("icons/play.svg"):
            self._editor_tabs.setTabIcon(idx, QIcon("icons/play.svg"))
        self._editor_tabs.setCurrentIndex(idx)

    def _load_example(self):
        """Carga la prueba de la maestra directamente."""
        path = "prueba_mtra.txt"
        if os.path.exists(path):
            self.open_file(path)
        else:
            self.new_file()

    # ═══════════════════════════════════════════════════════════
    # LAYOUT CENTRAL
    # ═══════════════════════════════════════════════════════════

    def _build_central(self):
        root = QWidget(); root.setObjectName("RootWidget")
        rl   = QVBoxLayout(root); rl.setContentsMargins(0,0,0,0); rl.setSpacing(0)

        self._splitter = QSplitter(Qt.Orientation.Horizontal)
        self._splitter.setObjectName("MainSplitter")
        self._splitter.setChildrenCollapsible(False)
        self._splitter.addWidget(self._build_editor_panel())
        self._splitter.addWidget(self._build_results_panel())
        self._splitter.setSizes([480, 840])

        rl.addWidget(self._splitter)
        self.setCentralWidget(root)

    def _build_editor_panel(self):
        panel  = QWidget(); panel.setObjectName("EditorPanel")
        layout = QVBoxLayout(panel); layout.setContentsMargins(0,0,0,0); layout.setSpacing(0)

        self._breadcrumb = FileBreadcrumb()
        layout.addWidget(self._breadcrumb)

        self._editor_tabs = QTabWidget()
        self._editor_tabs.setObjectName("EditorTabs")
        self._editor_tabs.setTabsClosable(True)
        self._editor_tabs.setDocumentMode(True)
        self._editor_tabs.setMovable(True)
        self._editor_tabs.tabCloseRequested.connect(self._close_tab)
        self._editor_tabs.currentChanged.connect(self._on_tab_changed)
        layout.addWidget(self._editor_tabs)
        return panel

    def _build_results_panel(self):
        panel  = QWidget(); panel.setObjectName("ResultsPanel")
        layout = QVBoxLayout(panel); layout.setContentsMargins(0,0,0,0); layout.setSpacing(0)
        layout.addWidget(self._make_phase_header())

        self._result_tabs = QTabWidget()
        self._result_tabs.setObjectName("ResultTabs")
        self._result_tabs.setDocumentMode(True)
        self._result_tabs.setMovable(True)
        layout.addWidget(self._result_tabs)

        # Tab 0 — Tokens (terminal HTML rica)
        self._lex_table = TokenTerminal()
        self._lex_table.show_empty()
        self._result_tabs.addTab(self._lex_table, "Tokens")

        # Tab 1 — Errores léxicos (terminal rojo)
        self._lex_err_term = ErrorTerminal(accent="#f28b82", label="ERRORES LÉXICOS")
        self._result_tabs.addTab(self._lex_err_term, "Err. Léxicos")

        # Tab 2 — AST gráfico
        self._ast_widget = SyntaxTreeWidget()
        self._result_tabs.addTab(self._ast_widget, "Árbol AST")

        # Tab 3 — Sintáctico texto (terminal visual rica)
        self._syn_text = SyntaxTerminal()
        self._result_tabs.addTab(self._syn_text, "Sintáctico")

        # Tab 4 — Errores sintácticos (terminal naranja)
        self._syn_err_term = ErrorTerminal(accent="#ffb74d", label="ERRORES SINTÁCTICOS")
        self._result_tabs.addTab(self._syn_err_term, "Err. Sint.")

        # Tab 5 — Consola
        self._console = CompilerConsole()
        self._result_tabs.addTab(self._console, "Consola")

        # Tab 6 — Árbol Anotado (semántico)
        self._sem_tree = SemanticTreePanel()
        self._result_tabs.addTab(self._sem_tree, "Árbol Anotado")

        # Tab 7 — Tabla de símbolos
        self._sym_table_term = SymbolTableTerminal()
        self._result_tabs.addTab(self._sym_table_term, "Tab. Símbolos")

        # Tab 8 — Errores semánticos
        self._sem_err_term = SemanticErrorTerminal()
        self._result_tabs.addTab(self._sem_err_term, "Err. Semánt.")

        # Tab 9 — Código Intermedio (.ci)
        self._ci_text = QTextBrowser()
        self._ci_text.setObjectName("CiText")
        self._ci_text.setOpenLinks(False)
        self._result_tabs.addTab(self._ci_text, "Cód. Intermedio")

        # Tab 10 — Código TM (.tm)
        self._tm_text = QTextBrowser()
        self._tm_text.setObjectName("TmText")
        self._tm_text.setOpenLinks(False)
        self._result_tabs.addTab(self._tm_text, "Cód. TM")

        # Tab 11 — Ejecución TM
        self._tm_exec = QTextBrowser()
        self._tm_exec.setObjectName("TmExec")
        self._tm_exec.setOpenLinks(False)
        self._result_tabs.addTab(self._tm_exec, "Ejecución TM")

        return panel

    def _make_phase_header(self):
        """Header del panel de resultados: pipeline completo con indicadores de estado."""
        container = QWidget(); container.setObjectName("PipelineContainer")
        vbox = QVBoxLayout(container); vbox.setContentsMargins(0,0,0,0); vbox.setSpacing(0)

        # ── Fila 1: título + pastillas léxico/sintáctico/semántico ──
        top = QWidget(); top.setObjectName("PanelHeader"); top.setFixedHeight(30)
        h = QHBoxLayout(top); h.setContentsMargins(12, 0, 12, 0); h.setSpacing(0)
        lbl = QLabel("RESULTADOS"); lbl.setObjectName("PanelTitle")
        h.addWidget(lbl)
        h.addSpacing(16)
        self._phase_pill_lex = self._make_phase_pill("Lexico")
        self._phase_pill_syn = self._make_phase_pill("Sintactico")
        self._phase_pill_sem = self._make_phase_pill("Semantico")
        h.addWidget(self._phase_pill_lex)
        h.addSpacing(6)
        h.addWidget(self._phase_pill_syn)
        h.addSpacing(6)
        h.addWidget(self._phase_pill_sem)
        h.addStretch()
        vbox.addWidget(top)

        # ── Fila 2: pipeline visual (pasos del compilador) ──
        pipe = QWidget(); pipe.setObjectName("PipelineBar")
        pipe.setFixedHeight(28)
        pipe.setStyleSheet(
            "#PipelineBar { background:#111417; border-bottom:1px solid #2a2a2a; }")
        ph = QHBoxLayout(pipe); ph.setContentsMargins(10, 0, 10, 0); ph.setSpacing(0)

        steps = [
            ("1  Lexico",     "_pp_lex"),
            ("2  Sintactico", "_pp_syn"),
            ("3  Semantico",  "_pp_sem"),
            ("4  Intermedio", "_pp_ci"),
            ("5  Codigo TM",  "_pp_tm"),
            ("6  Ejecutar",   "_pp_run"),
        ]
        arrow_css = "color:#333;font-size:9pt;padding:0 3px;"
        for i, (label, attr) in enumerate(steps):
            pill = QLabel(f"  {label}  ")
            pill.setFixedHeight(18)
            pill.setStyleSheet(
                "color:#444;background:#1e1e1e;border-radius:3px;"
                "font-size:7pt;font-weight:600;padding:0 4px;"
            )
            setattr(self, attr, pill)
            ph.addWidget(pill)
            if i < len(steps) - 1:
                arr = QLabel(">"); arr.setStyleSheet(arrow_css)
                ph.addWidget(arr)
        ph.addStretch()
        vbox.addWidget(pipe)
        return container

    def _set_pipeline_step(self, attr: str, state: str):
        """state: 'idle' | 'ok' | 'err' | 'running'"""
        pill = getattr(self, attr, None)
        if not pill:
            return
        styles = {
            "idle":    "color:#444;background:#1e1e1e;",
            "running": "color:#64b5f6;background:#0d2a44;",
            "ok":      "color:#81c784;background:#0a2a0a;",
            "err":     "color:#f28b82;background:#2a0a0a;",
        }
        css = styles.get(state, styles["idle"])
        pill.setStyleSheet(
            f"{css}border-radius:3px;font-size:7pt;font-weight:600;padding:0 4px;"
        )

    def _make_phase_pill(self, text: str) -> QLabel:
        lbl = QLabel(f"  {text}  ")
        lbl.setFixedHeight(18)
        lbl.setStyleSheet(
            "color:#444; background:#2a2a2a; border-radius:9px;"
            "font-size:7.5pt; font-weight:600; padding:0 2px;"
        )
        return lbl

    def _set_phase_pill(self, pill: QLabel, state: str):
        """state: 'idle' | 'ok' | 'err' | 'running'"""
        styles = {
            "idle":    ("color:#444; background:#2a2a2a;", ""),
            "running": ("color:#64b5f6; background:#0d2a44;", " ⟳"),
            "ok":      ("color:#81c784; background:#0a2a0a;", " ✓"),
            "err":     ("color:#f28b82; background:#2a0a0a;", " ✗"),
        }
        base, suffix = styles.get(state, styles["idle"])
        name = pill.text().strip().rstrip("⟳✓✗").strip()
        pill.setStyleSheet(
            f"{base} border-radius:9px; font-size:7.5pt;"
            "font-weight:600; padding:0 6px;"
        )
        pill.setText(f"  {name}{suffix}  ")

    def _make_panel_header(self, title):
        w = QWidget(); w.setObjectName("PanelHeader"); w.setFixedHeight(30)
        h = QHBoxLayout(w); h.setContentsMargins(14,0,14,0)
        lbl = QLabel(title); lbl.setObjectName("PanelTitle")
        h.addWidget(lbl); h.addStretch()
        return w

    def _make_lex_table(self):
        t = QTableWidget(); t.setObjectName("LexTable")
        t.setColumnCount(5)
        t.setHorizontalHeaderLabels(["#", "Tipo", "Lexema", "Ln", "Col"])
        hdr = t.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        t.setColumnWidth(0,44); t.setColumnWidth(3,52); t.setColumnWidth(4,46)
        t.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        t.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        t.setAlternatingRowColors(True)
        t.verticalHeader().setVisible(False)
        t.setFont(QFont("Menlo" if sys.platform=="darwin" else "Consolas", 10))
        t.setShowGrid(True)
        return t

    # ═══════════════════════════════════════════════════════════
    # TOOLBAR — sin labels de sección, solo iconos + texto
    # ═══════════════════════════════════════════════════════════

    def _build_toolbar(self):
        tb = self.addToolBar("Principal")
        tb.setObjectName("MainToolbar")
        tb.setMovable(False)
        tb.setIconSize(QSize(18, 18))
        tb.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        self._toolbar = tb   # guardamos referencia para animaciones

        def _sep(): tb.addSeparator()

        def _btn(icon_path, label, slot, tip=""):
            a = QAction(label, self)
            if os.path.exists(icon_path):
                a.setIcon(QIcon(icon_path))
            if tip:
                a.setToolTip(tip)
            a.triggered.connect(slot)
            tb.addAction(a)
            return a

        _btn("icons/file.svg",            "Nuevo",       self.new_file,       "Ctrl+N")
        _btn("icons/folder-open (2).svg", "Abrir",       self.open_file,      "Ctrl+O")
        _btn("icons/save.svg",            "Guardar",     self.save_file,      "Ctrl+S")
        _btn("icons/archive.svg",         "Guardar como",self.save_as_file,   "Ctrl+Shift+S")
        _sep()
        self._lex_action = _btn("icons/captions.svg",  "Léxico",     self.run_lexer,  "F5")
        self._syn_action = _btn("icons/blanket.svg",   "Sintáctico", self.run_parser, "F6")
        self._sem_action = _btn("icons/message-circle-captions.svg", "Semántico",
                                self.run_semantic, "Análisis semántico")
        _btn("icons/monitor-wide.svg",            "Intermedio", self.run_intermediate)
        _sep()
        run_icon = "icons/run.svg"
        if not os.path.exists(run_icon):
            run_icon = "icons/play.svg"
        self._run_action = _btn(run_icon, "Ejecutar", self.run_all, "F7 — Compilar todo")
        _sep()
        _btn("icons/x-circle.svg", "Cerrar tab",
             lambda: self._close_tab(self._editor_tabs.currentIndex()))
        _sep()
        theme_a = QAction("Temas", self)
        theme_a.triggered.connect(self._show_theme_dialog)
        tb.addAction(theme_a)

    # ═══════════════════════════════════════════════════════════
    # MENÚ
    # ═══════════════════════════════════════════════════════════

    def _build_menu(self):
        mb = self.menuBar()

        # ── Archivo ──
        fm = mb.addMenu("Archivo")
        self._act(fm, "Nuevo",             "Ctrl+N",       self.new_file)
        self._act(fm, "Abrir…",            "Ctrl+O",       self.open_file)

        # Abrir recientes
        self._recent_menu = fm.addMenu("Abrir reciente")
        self._refresh_recent_menu()

        fm.addSeparator()
        self._act(fm, "Guardar",           "Ctrl+S",       self.save_file)
        self._act(fm, "Guardar como…",     "Ctrl+Shift+S", self.save_as_file)
        self._act(fm, "Exportar como…",    "Ctrl+E",       self.export_as)
        fm.addSeparator()
        self._act(fm, "Abrir PDF…",        None,           self.open_pdf)
        fm.addSeparator()
        self._act(fm, "Cerrar pestaña",       "Ctrl+W",
                  lambda: self._close_tab(self._editor_tabs.currentIndex()))
        self._act(fm, "Reabrir tab cerrado", "Ctrl+Shift+T", self._reopen_closed_tab)
        self._act(fm, "Salir",               "Ctrl+Q",       self.close)

        # ── Editar ──
        em = mb.addMenu("Editar")
        self._act(em,"Deshacer","Ctrl+Z",lambda:self._ed() and self._ed().undo())
        self._act(em,"Rehacer","Ctrl+Y",lambda:self._ed() and self._ed().redo())
        em.addSeparator()
        self._act(em,"Cortar","Ctrl+X",lambda:self._ed() and self._ed().cut())
        self._act(em,"Copiar","Ctrl+C",lambda:self._ed() and self._ed().copy())
        self._act(em,"Pegar","Ctrl+V",lambda:self._ed() and self._ed().paste())
        em.addSeparator()
        self._act(em,"Seleccionar todo","Ctrl+A",lambda:self._ed() and self._ed().selectAll())
        self._act(em,"Buscar","Ctrl+F",self._find)
        self._act(em,"Buscar y Reemplazar","Ctrl+H",lambda: self._show_find_replace(replace_mode=True))
        em.addSeparator()
        self._act(em,"Zoom +","Ctrl++",lambda:self._ed() and self._ed().zoomIn(2))
        self._act(em,"Zoom -","Ctrl+-",lambda:self._ed() and self._ed().zoomOut(2))

        # ── Analizar ──
        an = mb.addMenu("Analizar")
        self._act(an,"Análisis léxico","F5",self.run_lexer)
        self._act(an,"Análisis sintáctico","F6",self.run_parser)
        self._act(an,"Análisis semántico",None,self.run_semantic)
        self._act(an,"Código intermedio",None,self.run_intermediate)
        self._act(an,"Compilar todo","F7",self.run_all)
        an.addSeparator()
        self._act(an,"Exportar AST como .txt","Ctrl+Shift+E", self.export_ast)
        self._act(an,"Exportar reporte semántico…","Ctrl+Alt+E", self.export_semantic)
        self._act(an,"Limpiar resultados",None,self.clear_all)

        # ── Ejemplos ──
        ex = mb.addMenu("Ejemplos")
        _D  = "tests/ejercicios_pdf/"
        _DE = "tests/ejemplos/"
        _grupos = [
            ("Grupo 10  (REVISION)", [
                ("10.1 — Perimetro y area rectangulo  (secuencial)",   _D + "g10_e1_rectangulo.txt"),
                ("10.2 — Aumento por categoria  (selectivo)",          _D + "g10_e2_aumento_categoria.txt"),
                ("10.3 — Mayor de tres reales  (selectivo)",           _D + "g10_e3_mayor_de_tres_reales.txt"),
                ("10.4 — Numeros perfectos <= N  (repetitivo)",        _D + "g10_e4_perfectos.txt"),
                ("10.5 — Estadio, 5 localidades  (repetitivo)",        _D + "g10_e5_estadio.txt"),
            ]),
            ("Grupo 1", [
                ("1.1 — Invertir A, B, C, D  (secuencial)",           _D + "g01_e1_invertir_abcd.txt"),
                ("1.2 — Positivo / negativo / nulo  (selectivo)",     _D + "g01_e2_signo.txt"),
                ("1.3 — Orden creciente = 1  (selectivo)",            _D + "g01_e3_orden_creciente.txt"),
                ("1.4 — Fibonacci, termino N  (repetitivo)",          _D + "g01_e4_fibonacci.txt"),
                ("1.5 — Lluvias NORTE / CENTRO / SUR  (repetitivo)",  _D + "g01_e5_lluvias.txt"),
            ]),
            ("Grupo 7", [
                ("7.1 — (A + B)^2 / 3  (secuencial)",                 _D + "g07_e1_formula_AB.txt"),
                ("7.2 — Positivo / negativo / nulo  (selectivo)",     _D + "g01_e2_signo.txt"),
                ("7.3 — Tres numeros en orden creciente  (selectivo)", _D + "g07_e3_orden_creciente_imprimir.txt"),
                ("7.4 — Elecciones, 4 candidatos  (repetitivo)",      _D + "g07_e4_elecciones.txt"),
                ("7.5 — Fabricas, produccion anual  (repetitivo)",    _D + "g03_e5_fabricas.txt"),
            ]),
        ]
        for _nombre, _items in _grupos:
            sub = ex.addMenu(_nombre)
            for label, path in _items:
                a = QAction(label, self)
                a.triggered.connect(lambda _, p=path: self._open_example(p))
                sub.addAction(a)

        # ── Temas ──
        thm = mb.addMenu("Temas")
        _mod = ["dark_pro","pure_black","pure_white","light_pro",
                "cyber_blue","tokyo_night","catppuccin","monokai","nord",
                "synthwave","midnight"]
        _cls = ["dracula","ocean","sunset","forest","neon","hacker"]
        thm.addSection("Modernos")
        for k in _mod:
            a = QAction(ThemeManager.label(k), self)
            a.triggered.connect(lambda _, key=k: self._apply_theme(key))
            thm.addAction(a)
        thm.addSeparator()
        thm.addSection("Clásicos")
        for k in _cls:
            a = QAction(ThemeManager.label(k), self)
            a.triggered.connect(lambda _, key=k: self._apply_theme(key))
            thm.addAction(a)

        # ── Ver ──
        vm = mb.addMenu("Ver")
        self._act(vm, "Paleta de comandos",    "Ctrl+Shift+P", self._show_command_palette)
        self._act(vm, "Atajos de teclado",     "Ctrl+K Ctrl+S", self._show_shortcuts_dialog)
        vm.addSeparator()
        self._act(vm, "Ir a línea…",           "Ctrl+G",       self._goto_line)
        vm.addSeparator()
        self._act(vm, "Zoom +",                "Ctrl++",       lambda: self._ed() and self._ed().zoomIn(2))
        self._act(vm, "Zoom -",                "Ctrl+-",       lambda: self._ed() and self._ed().zoomOut(2))
        self._act(vm, "Zoom reset",            "Ctrl+0",       self._zoom_reset)

        # ── Acerca de ──
        ab = mb.addMenu("Acerca de")
        self._act(ab,"Desarrolladores",None,self._show_about)

    def _act(self, menu, label, shortcut, slot):
        a = QAction(label, self)
        if shortcut:
            a.setShortcut(QKeySequence(shortcut))
        if slot:
            a.triggered.connect(slot)
        menu.addAction(a)
        return a

    # ═══════════════════════════════════════════════════════════
    # STATUS BAR
    # ═══════════════════════════════════════════════════════════

    def _build_statusbar(self):
        sb = self.statusBar()
        self._lbl_cursor  = QLabel("Ln: 1   Col: 1")
        self._lbl_tokens  = QLabel("Tokens: —")
        self._lbl_chars   = QLabel("")
        self._lbl_errors  = QLabel("")
        self._lbl_status  = QLabel("● Listo")
        self._lbl_status.setObjectName("StatusIndicator")

        sb.addWidget(self._lbl_cursor)
        sb.addWidget(self._vsep())
        sb.addWidget(self._lbl_tokens)
        sb.addWidget(self._vsep())
        sb.addWidget(self._lbl_chars)
        sb.addWidget(self._vsep())
        sb.addWidget(self._lbl_errors)

        hint = QLabel("Ctrl+Shift+P")
        hint.setStyleSheet(
            "color:rgba(255,255,255,0.45);font-size:8pt;"
            "padding:0 10px;letter-spacing:0.5px;"
        )
        hint.setCursor(Qt.CursorShape.PointingHandCursor)
        hint.mousePressEvent = lambda _: self._show_command_palette()
        sb.addWidget(hint)

        sb.addPermanentWidget(self._lbl_status)
        if _IN_VENV:
            vl = QLabel("🐍 venv"); vl.setObjectName("VenvLabel")
            sb.addPermanentWidget(self._vsep())
            sb.addPermanentWidget(vl)

    def _update_error_counter(self, lex_n: int = 0, syn_n: int = 0, sem_n: int = 0):
        total = lex_n + syn_n + sem_n
        if total == 0:
            self._lbl_errors.setText("")
        else:
            parts = []
            if lex_n:
                parts.append(f"⚠ {lex_n} léx.")
            if syn_n:
                parts.append(f"✖ {syn_n} sint.")
            if sem_n:
                parts.append(f"◈ {sem_n} sem.")
            self._lbl_errors.setText("   ".join(parts))
            self._lbl_errors.setStyleSheet(
                "color:#f28b82;font-size:8.5pt;font-weight:600;"
            )

    def _vsep(self):
        f = QFrame(); f.setFrameShape(QFrame.Shape.VLine)
        f.setStyleSheet("color:rgba(255,255,255,0.2);margin:3px 2px;")
        return f

    def _set_status(self, text, color="white"):
        self._lbl_status.setText(text)
        self._lbl_status.setStyleSheet(f"color:{color};font-weight:bold;")

    # ── Animación de botones ─────────────────────────────────────

    def _pulse_button(self, action: QAction, ok: bool):
        """Ilumina brevemente el botón verde (ok) o rojo (error)."""
        btn = self._toolbar.widgetForAction(action)
        if not btn:
            return
        color = "#2d6a35" if ok else "#6a2d2d"
        border = "#4caf50" if ok else "#e57373"
        btn.setStyleSheet(
            f"QToolButton {{ background:{color}; border:1px solid {border};"
            f" border-radius:5px; }}"
        )
        QTimer.singleShot(1200, lambda: btn.setStyleSheet(""))

    # ── Tabs dinámicas ───────────────────────────────────────────

    def _update_lex_tabs(self, n_tokens: int, n_errors: int):
        """Actualiza las pestañas léxicas con estado visual."""
        if n_errors:
            self._result_tabs.setTabText(0, f"Tokens  ({n_tokens})")
            self._result_tabs.setTabText(1, f"Err. Léxicos  ✗ {n_errors}")
        else:
            self._result_tabs.setTabText(0, f"Tokens  ✓ {n_tokens}")
            self._result_tabs.setTabText(1, "Err. Léxicos  ✓")

    def _update_syn_tabs(self, n_errors: int):
        """Actualiza las pestañas sintácticas con estado visual."""
        if n_errors:
            self._result_tabs.setTabText(3, "Sintáctico")
            self._result_tabs.setTabText(4, f"Err. Sint.  ✗ {n_errors}")
        else:
            self._result_tabs.setTabText(3, "Sintáctico  ✓")
            self._result_tabs.setTabText(4, "Err. Sint.  ✓")

    def _update_sem_tabs(self, n_errors: int):
        """Actualiza las pestañas semánticas con estado visual."""
        if n_errors:
            self._result_tabs.setTabText(6, "Árbol Anotado")
            self._result_tabs.setTabText(8, f"Err. Semánt.  ✗ {n_errors}")
        else:
            self._result_tabs.setTabText(6, "Árbol Anotado  ✓")
            self._result_tabs.setTabText(8, "Err. Semánt.  ✓")

    def _reset_tabs(self):
        """Resetea todas las pestañas a sus nombres originales."""
        names = ["Tokens", "Err. Léxicos", "Árbol AST",
                 "Sintáctico", "Err. Sint.", "Consola",
                 "Árbol Anotado", "Tab. Símbolos", "Err. Semánt.",
                 "Cód. Intermedio", "Cód. TM", "Ejecución TM"]
        for i, name in enumerate(names):
            if i < self._result_tabs.count():
                self._result_tabs.setTabText(i, name)

    # ═══════════════════════════════════════════════════════════
    # EDITOR helpers
    # ═══════════════════════════════════════════════════════════

    def _ed(self):
        w = self._editor_tabs.currentWidget()
        return w if isinstance(w, CodeEditor) else None

    def _update_cursor(self):
        e = self._ed()
        if e:
            c = e.textCursor()
            self._lbl_cursor.setText(f"Ln: {c.blockNumber()+1}   Col: {c.columnNumber()+1}")
            text = e.toPlainText()
            chars = len(text)
            words = len(text.split()) if text.strip() else 0
            lines = text.count('\n') + 1 if text else 0
            self._lbl_chars.setText(f"{lines} lín  {words} pal  {chars} car")

    def _on_tab_changed(self, _):
        self._update_cursor()
        self._update_breadcrumb()

    def _update_breadcrumb(self):
        e  = self._ed()
        fp = getattr(e, "file_path", None) if e else None
        self._breadcrumb.update_path(fp)

    def _set_tab_icon(self, index, file_path=""):
        ext = os.path.splitext(file_path)[1].lower() if file_path else ""
        icon_path = ("icons/python-venv.svg" if _IN_VENV else "icons/python.svg") \
                    if ext == ".py" else "icons/file.svg"
        if os.path.exists(icon_path):
            self._editor_tabs.setTabIcon(index, QIcon(icon_path))

    # ═══════════════════════════════════════════════════════════
    # ARCHIVOS
    # ═══════════════════════════════════════════════════════════

    def new_file(self):
        e = CodeEditor()
        idx = self._editor_tabs.addTab(e, "Sin título")
        self._editor_tabs.setCurrentIndex(idx)
        self._set_tab_icon(idx, "")
        e.cursorPositionChanged.connect(self._update_cursor)
        e.file_modified.connect(lambda: self._mark_tab_modified(e))

    def open_file(self, path=""):
        if not path:
            # ── Multi-archivo: getOpenFileNames ──
            paths, _ = QFileDialog.getOpenFileNames(self, "Abrir archivo(s)", "", _CODE_EXTS)
            if not paths:
                return
            for p in paths:
                self._open_single_file(p)
            return
        self._open_single_file(path)

    def _open_single_file(self, path: str):
        """Abre un único archivo en una nueva pestaña."""
        try:
            with open(path, "r", encoding="utf-8") as f:
                content = f.read()
        except UnicodeDecodeError:
            try:
                with open(path, "r", encoding="latin-1") as f:
                    content = f.read()
            except Exception as exc:
                QMessageBox.warning(self, "Error al abrir", str(exc)); return
        except Exception as exc:
            QMessageBox.warning(self, "Error al abrir", str(exc)); return

        e = CodeEditor(); e.setPlainText(content); e.file_path = path
        e.mark_saved()
        e.cursorPositionChanged.connect(self._update_cursor)
        e.file_modified.connect(lambda: self._mark_tab_modified(e))
        idx = self._editor_tabs.addTab(e, os.path.basename(path))
        self._editor_tabs.setCurrentIndex(idx)
        self._set_tab_icon(idx, path)
        self._add_recent(path)

    def save_file(self):
        e = self._ed()
        if not e: return
        if hasattr(e, "file_path") and e.file_path:
            try:
                with open(e.file_path, "w", encoding="utf-8") as f:
                    f.write(e.toPlainText())
                e.mark_saved()
                self._mark_tab_saved(self._editor_tabs.currentIndex())
                self._set_status("● Guardado ✔", "#81c784")
                QTimer.singleShot(2000, lambda: self._set_status("● Listo"))
            except Exception as exc:
                QMessageBox.warning(self, "Error al guardar", str(exc))
        else:
            self.save_as_file()

    def save_as_file(self):
        e = self._ed()
        if not e: return
        path, _ = QFileDialog.getSaveFileName(self, "Guardar como", "", _SAVE_EXTS)
        if not path: return
        with open(path, "w", encoding="utf-8") as f:
            f.write(e.toPlainText())
        e.file_path = path
        idx = self._editor_tabs.currentIndex()
        self._editor_tabs.setTabText(idx, os.path.basename(path))
        self._set_tab_icon(idx, path)
        self._update_breadcrumb()
        self._add_recent(path)

    def export_as(self):
        """Exportar el contenido actual con un formato diferente."""
        e = self._ed()
        if not e: return
        path, _ = QFileDialog.getSaveFileName(
            self, "Exportar como", "",
            "C++ (*.cpp);;C (*.c);;Java (*.java);;Python (*.py)"
            ";;JavaScript (*.js);;HTML (*.html);;Texto (*.txt)"
        )
        if not path: return
        with open(path, "w", encoding="utf-8") as f:
            f.write(e.toPlainText())
        self._console.ok(f"Exportado: {os.path.basename(path)}")
        self._set_status("● Exportado ✔", "#81c784")
        QTimer.singleShot(2000, lambda: self._set_status("● Listo"))

    def open_pdf(self):
        """Intenta abrir un PDF como texto plano."""
        path, _ = QFileDialog.getOpenFileName(self, "Abrir PDF", "", "PDF (*.pdf)")
        if not path: return

        try:
            import fitz  # PyMuPDF
            doc  = fitz.open(path)
            text = "\n".join(page.get_text() for page in doc)
            doc.close()
        except ImportError:
            try:
                import pdfplumber
                with pdfplumber.open(path) as pdf:
                    text = "\n".join(p.extract_text() or "" for p in pdf.pages)
            except ImportError:
                QMessageBox.information(
                    self, "PDF no disponible",
                    "Para abrir PDFs instala PyMuPDF:\n\n  pip install pymupdf\n\n"
                    "o pdfplumber:\n\n  pip install pdfplumber"
                )
                return
            except Exception as exc:
                QMessageBox.warning(self, "Error al abrir PDF", str(exc)); return
        except Exception as exc:
            QMessageBox.warning(self, "Error al abrir PDF", str(exc)); return

        e = CodeEditor(); e.setPlainText(text)
        name = os.path.basename(path)
        idx  = self._editor_tabs.addTab(e, name)
        self._editor_tabs.setCurrentIndex(idx)
        e.cursorPositionChanged.connect(self._update_cursor)
        self._console.ok(f"PDF cargado como texto: {name}")

    def _close_tab(self, index):
        e = self._editor_tabs.widget(index)
        if e:
            self._closed_tabs.append({
                "content":   e.toPlainText(),
                "title":     self._editor_tabs.tabText(index),
                "file_path": getattr(e, "file_path", None),
            })
        self._editor_tabs.removeTab(index)
        if self._editor_tabs.count() == 0:
            self.new_file()

    def _auto_save(self):
        e = self._ed()
        if e and hasattr(e, "file_path"):
            try:
                with open(e.file_path, "w", encoding="utf-8") as f:
                    f.write(e.toPlainText())
            except Exception:
                pass

    # ── Archivos recientes ──────────────────────────────────────

    def _add_recent(self, path):
        if path in self._recent_files:
            self._recent_files.remove(path)
        self._recent_files.insert(0, path)
        self._recent_files = self._recent_files[:10]
        self._settings.setValue("recent_files", self._recent_files)
        self._refresh_recent_menu()

    def _refresh_recent_menu(self):
        self._recent_menu.clear()
        if not self._recent_files:
            a = QAction("(vacío)", self); a.setEnabled(False)
            self._recent_menu.addAction(a)
            return
        for fp in self._recent_files:
            a = QAction(os.path.basename(fp), self)
            a.setToolTip(fp)
            a.triggered.connect(lambda _, p=fp: self.open_file(p))
            self._recent_menu.addAction(a)
        self._recent_menu.addSeparator()
        clr = QAction("Limpiar recientes", self)
        clr.triggered.connect(self._clear_recent)
        self._recent_menu.addAction(clr)

    def _clear_recent(self):
        self._recent_files = []
        self._settings.setValue("recent_files", [])
        self._refresh_recent_menu()

    # ═══════════════════════════════════════════════════════════
    # ANÁLISIS LÉXICO
    # ═══════════════════════════════════════════════════════════

    @_guard("análisis léxico")
    def run_lexer(self):
        e = self._ed()
        if not e: return
        code = e.toPlainText().strip()
        if not code:
            self._console.warning("El editor está vacío."); return

        self._console.separator("ANÁLISIS LÉXICO")
        self._console.info("Iniciando análisis léxico...")
        self._set_status("● Analizando léxico…", "#64b5f6")

        tokens, lex_errors = tokenize(code)

        # Terminal de tokens
        self._lex_table.show_tokens(tokens)

        try:
            with open("tokens.txt", "w", encoding="utf-8") as f:
                f.write("TIPO\tLEXEMA\tLINEA\tCOLUMNA\n" + "-"*55 + "\n")
                for t in tokens:
                    f.write(f"{t[0]}\t{t[1]}\t{t[2]}\t{t[3]}\n")
        except Exception:
            pass

        # Terminal de errores léxicos
        self._lex_err_term.show_lex_errors(lex_errors)

        self._lbl_tokens.setText(f"Tokens: {len(tokens)}")
        self._update_error_counter(lex_n=len(lex_errors))

        # ── Resaltar líneas con error léxico en el editor ──
        lex_err_lines = [err[1] for err in lex_errors]
        e.highlight_error_lines(lex_lines=lex_err_lines)

        if lex_errors:
            self._console.warning(f"{len(lex_errors)} error(es) léxico(s) — ver pestaña.")
            self._set_status(f"● {len(lex_errors)} error(es) léxico(s)", "#ffb74d")
            self._pulse_button(self._lex_action, ok=False)
            self._set_phase_pill(self._phase_pill_lex, "err")
            self._set_pipeline_step("_pp_lex", "err")
        else:
            self._console.ok(f"Léxico OK — {len(tokens)} tokens.")
            self._set_status("● Léxico OK", "#81c784")
            self._pulse_button(self._lex_action, ok=True)
            self._set_phase_pill(self._phase_pill_lex, "ok")
            self._set_pipeline_step("_pp_lex", "ok")

        # ── Tabs dinámicas ──
        self._update_lex_tabs(n_tokens=len(tokens), n_errors=len(lex_errors))
        self._result_tabs.setCurrentIndex(0)

    # ═══════════════════════════════════════════════════════════
    # ANÁLISIS SINTÁCTICO
    # ═══════════════════════════════════════════════════════════

    @_guard("análisis sintáctico")
    def run_parser(self):
        e = self._ed()
        if not e: return
        code = e.toPlainText().strip()
        if not code:
            self._console.warning("El editor está vacío."); return

        # ── Primero correr el léxico (necesario para tener tokens) ──
        tokens, lex_errors = tokenize(code)

        # Actualizar tabla de tokens y archivo tokens.txt silenciosamente
        self._lex_table.show_tokens(tokens)
        self._lbl_tokens.setText(f"Tokens: {len(tokens)}")
        try:
            with open("tokens.txt", "w", encoding="utf-8") as f:
                f.write("TIPO\tLEXEMA\tLINEA\tCOLUMNA\n" + "-"*55 + "\n")
                for t in tokens:
                    f.write(f"{t[0]}\t{t[1]}\t{t[2]}\t{t[3]}\n")
        except Exception:
            pass

        self._console.separator("ANÁLISIS SINTÁCTICO")
        if lex_errors:
            self._console.warning(f"{len(lex_errors)} error(es) léxico(s) detectados.")
        self._console.info("Iniciando análisis sintáctico...")
        self._set_status("● Analizando sintaxis...", "#64b5f6")

        parser = Parser(tokens)
        ast = parser.parse()
        parser.save_errors()
        self._last_ast = ast   # guardado para análisis semántico

        self._ast_widget.clear()
        if ast:
            self._ast_widget.load_ast(ast)
            self._console.ok("AST generado correctamente.")

        self._syn_text.show_header(n_tokens=len(tokens))
        if ast:
            self._print_ast_text(ast, 0, prefix="", is_last=True)
        else:
            self._syn_text.show_empty()
        if not parser.errors:
            self._syn_text.show_ok()
        self._syn_text.show_footer()

        # Terminal de errores sintácticos
        self._syn_err_term.show_syn_errors(parser.errors)

        # ── Extraer líneas con error sintáctico para resaltar ──
        syn_err_lines = []
        for err in parser.errors:
            m = re.search(r'línea\s+(\d+)', err.lower())
            if m:
                syn_err_lines.append(int(m.group(1)))

        e = self._ed()
        if e:
            e.highlight_error_lines(lex_lines=[], syn_lines=syn_err_lines)

        self._update_error_counter(syn_n=len(parser.errors))
        if parser.errors:
            for err in parser.errors:
                self._console.error(err)
            self._set_status(f"● {len(parser.errors)} error(es) sintáctico(s)", "#e57373")
            self._pulse_button(self._syn_action, ok=False)
            self._set_phase_pill(self._phase_pill_syn, "err")
            self._set_pipeline_step("_pp_syn", "err")
            self._result_tabs.setCurrentIndex(4)
        else:
            self._console.ok("Sintáctico correcto — sin errores.")
            self._set_status("● Sintáctico OK", "#81c784")
            self._pulse_button(self._syn_action, ok=True)
            self._set_phase_pill(self._phase_pill_syn, "ok")
            self._set_pipeline_step("_pp_syn", "ok")
            self._result_tabs.setCurrentIndex(2)

        # ── Tabs dinámicas sintáctico ──
        self._update_lex_tabs(n_tokens=len(tokens), n_errors=len(lex_errors))
        self._update_syn_tabs(n_errors=len(parser.errors))

    def _print_ast_text(self, node, level: int, prefix: str = "", is_last: bool = True):
        """Renderiza recursivamente el AST en SyntaxTerminal con ramas unicode."""
        if not node:
            return
        self._syn_text.append_node(
            node_type = node.node_type,
            value     = node.value,
            line      = node.line,
            col       = getattr(node, 'column', None),
            level     = level,
            is_last   = is_last,
            prefix    = prefix,
        )
        # Calcular el prefijo para los hijos
        child_prefix = prefix + ("   " if is_last else "│  ")
        children = [c for c in node.children if c is not None]
        for i, child in enumerate(children):
            self._print_ast_text(
                child,
                level + 1,
                prefix  = child_prefix,
                is_last = (i == len(children) - 1),
            )

    def _mark_error_line(self, text):
        e = self._ed()
        if not e: return
        m = re.search(r'línea\s+(\d+)', text.lower())
        if not m: return
        cursor = e.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.Start)
        for _ in range(int(m.group(1)) - 1):
            cursor.movePosition(QTextCursor.MoveOperation.Down)
        e.setTextCursor(cursor)

    # ═══════════════════════════════════════════════════════════
    # EJECUTAR / STUBS
    # ═══════════════════════════════════════════════════════════

    def export_ast(self):
        """Exporta el árbol sintáctico como archivo de texto con ramas unicode."""
        text = self._syn_text.toPlainText().strip()
        if not text:
            QMessageBox.information(self, "Exportar AST",
                "Primero ejecuta el análisis sintáctico (F6).")
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Exportar Árbol Sintáctico", "arbol_sintactico.txt",
            "Texto (*.txt);;Todos los archivos (*)"
        )
        if not path:
            return
        from datetime import datetime as _dt
        header = (
            "=" * 60 + "\n"
            "  ÁRBOL SINTÁCTICO ABSTRACTO (AST)\n"
            f"  Generado: {_dt.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
            "=" * 60 + "\n\n"
        )
        with open(path, "w", encoding="utf-8") as f:
            f.write(header + text)
        self._console.ok(f"AST exportado → {os.path.basename(path)}")
        self._set_status("● AST exportado ✔", "#81c784")
        QTimer.singleShot(2000, lambda: self._set_status("● Listo"))

    def run_semantic(self):
        """Análisis semántico; ningún fallo interno debe tumbar el IDE."""
        old = sys.getrecursionlimit()
        sys.setrecursionlimit(max(old, 20000))       # expresiones muy anidadas
        try:
            self._run_semantic()
        except Exception as ex:   # noqa: BLE001 — se reporta en consola y en la barra
            self._console.error(
                f"Error interno del análisis semántico: {type(ex).__name__}: {ex}")
            self._set_status("● Error interno en el análisis semántico", "#f28b82")
            self._set_phase_pill(self._phase_pill_sem, "err")
        finally:
            sys.setrecursionlimit(old)

    def _run_semantic(self):
        e = self._ed()
        if not e:
            return
        code = e.toPlainText().strip()
        if not code:
            self._console.warning("El editor está vacío."); return

        self._console.separator("ANÁLISIS SEMÁNTICO")
        self._console.info("Iniciando análisis semántico...")
        self._set_status("● Analizando semántica...", "#64b5f6")

        # Siempre re-parsear el código actual (nunca analizar un AST viejo)
        tokens, lex_errors = tokenize(code)
        parser = Parser(tokens)
        ast = parser.parse()
        self._last_ast = ast
        if lex_errors or parser.errors:
            self._console.warning(
                f"El código tiene {len(lex_errors)} error(es) léxico(s) y "
                f"{len(parser.errors)} sintáctico(s); el análisis semántico "
                f"se hace sobre el AST parcial.")

        analyzer = SemanticAnalyzer()
        annotated = analyzer.analyze(ast)
        self._last_sem = analyzer
        fp = getattr(e, "file_path", None)
        self._last_sem_src = os.path.basename(fp) if fp else None

        # ── Árbol anotado / original (tab 6) ──
        self._sem_tree.load(ast, annotated, n_errors=len(analyzer.errors))

        # ── Tabla de símbolos (tab 7) ──
        self._sym_table_term.show_table(analyzer.symbol_table.all_entries())

        # ── Errores semánticos (tab 8) ──
        self._sem_err_term.show_errors(analyzer.errors)

        # ── Resaltado en el editor + contador ──
        sem_lines = sorted({err.line for err in analyzer.errors if err.line})
        e.highlight_semantic_lines(sem_lines)
        self._update_error_counter(lex_n=len(lex_errors), syn_n=len(parser.errors),
                                   sem_n=len(analyzer.errors))

        # ── Consola ──
        if analyzer.errors:
            for err in analyzer.errors:
                self._console.error(str(err))
            self._console.error(f"{len(analyzer.errors)} error(es) semántico(s).")
            self._set_status(f"● {len(analyzer.errors)} error(es) semántico(s)", "#f28b82")
            self._pulse_button(self._sem_action, ok=False)
            self._set_phase_pill(self._phase_pill_sem, "err")
            self._set_pipeline_step("_pp_sem", "err")
            self._result_tabs.setCurrentIndex(8)
        else:
            n_syms = len(analyzer.symbol_table.all_entries())
            self._console.ok(f"Semántico correcto — {n_syms} símbolo(s) declarado(s).")
            self._set_status("● Semántico OK", "#81c784")
            self._pulse_button(self._sem_action, ok=True)
            self._set_phase_pill(self._phase_pill_sem, "ok")
            self._set_pipeline_step("_pp_sem", "ok")
            self._result_tabs.setCurrentIndex(7)

        self._update_sem_tabs(n_errors=len(analyzer.errors))

    def export_semantic(self):
        """Exporta árbol anotado, tabla de símbolos y errores semánticos a .txt."""
        if self._last_sem is None:
            QMessageBox.information(self, "Exportar reporte semántico",
                "Primero ejecuta el análisis semántico.")
            return
        e = self._ed()
        fp = getattr(e, "file_path", None) if e else None
        start = os.path.dirname(os.path.abspath(fp)) if fp else os.getcwd()
        folder = QFileDialog.getExistingDirectory(
            self, "Carpeta donde guardar el reporte semántico", start)
        if not folder:
            return
        try:
            paths = semantic_report.export_reports(
                folder, self._last_sem, self._last_sem_src)
        except OSError as ex:
            QMessageBox.critical(self, "Exportar reporte semántico",
                                 f"No se pudo escribir en la carpeta:\n{ex}")
            return
        for p in paths:
            self._console.ok(f"Exportado → {os.path.basename(p)}")
        self._set_status("● Reporte semántico exportado ✔", "#81c784")
        QTimer.singleShot(2500, lambda: self._set_status("● Listo"))

    def run_intermediate(self):
        """Genera código intermedio (.ci) + TM (.tm) + ejecuta en el simulador."""
        try:
            self._run_intermediate()
        except Exception as ex:
            self._console.error(
                f"Error interno en generación de código: {type(ex).__name__}: {ex}")
            self._set_status("● Error en generación de código", "#f28b82")

    def _run_intermediate(self):
        """Solo genera código intermedio (.ci) y TM (.tm) — sin ejecutar el simulador."""
        e = self._ed()
        if not e:
            return
        self._clear_codegen_views()      # nunca mostrar .ci/.tm/ejecución de otro fuente
        code = e.toPlainText().strip()
        if not code:
            self._console.warning("El editor está vacío."); return

        self._console.separator("CÓDIGO INTERMEDIO")
        self._console.info("Compilando: Léxico → Sintáctico → Semántico → Cód. Intermedio...")
        self._set_status("● Generando código intermedio...", "#64b5f6")

        tokens, lex_errors = tokenize(code)
        parser = Parser(tokens)
        ast = parser.parse()

        analyzer = SemanticAnalyzer()
        annotated = analyzer.analyze(ast)

        if self._codegen_blocked(len(lex_errors), len(parser.errors),
                                 len(analyzer.errors)):
            return

        # ── Código intermedio (.ci) ──
        ci_gen = IntermediateGenerator()
        ci_lines = ci_gen.generate(annotated)
        ci_text = "\n".join(ci_lines)
        self._ci_text.setHtml(self._render_ci_html(ci_lines))
        self._result_tabs.setTabText(9, f"Cód. Intermedio  ({len(ci_lines)} líneas)")

        # ── Código TM (.tm) ──
        cg = CodeGenerator(analyzer.symbol_table)
        tm_lines = cg.generate(annotated)
        tm_text = "\n".join(tm_lines)
        exts = cg.extensions_used
        self._tm_text.setHtml(self._render_tm_html(tm_lines, exts))
        self._report_tm_mode(exts)
        self._result_tabs.setTabText(10, f"Cód. TM  ({len(tm_lines)} instrucciones)")

        fp = getattr(e, "file_path", None)
        if fp:
            base = os.path.splitext(fp)[0]
            try:
                with open(base + ".tm", "w", encoding="utf-8") as f:
                    f.write(tm_text)
                with open(base + ".ci", "w", encoding="utf-8") as f:
                    f.write(ci_text)
                self._console.ok(f"Archivos guardados: {os.path.basename(base)}.tm / .ci")
            except OSError as ex:
                self._console.warning(f"No se pudo guardar .tm/.ci: {ex}")

        self._console.ok(f"Código intermedio generado: {len(ci_lines)} líneas | "
                         f"Código TM: {len(tm_lines)} instrucciones")
        self._set_status("✓ Código intermedio listo", "#81c995")
        self._set_pipeline_step("_pp_ci", "ok")
        self._set_pipeline_step("_pp_tm", "ok")
        QTimer.singleShot(200, lambda: self._result_tabs.setCurrentIndex(9))

    _EXT_NOTICE = ("Este programa usa extensiones ({ops}): solo corre en el "
                   "simulador del IDE, no en el tm.c de Louden.")

    def _report_tm_mode(self, exts: list):
        """Avisa en consola si el .tm es TM estándar o usa extensiones del IDE."""
        if exts:
            self._console.warning(self._EXT_NOTICE.format(ops=", ".join(exts)))
        else:
            self._console.info("Modo TM estándar: el .tm usa solo instrucciones de "
                               "Louden (corre también en tm.c).")

    def _ext_banner_html(self, exts: list) -> str:
        if not exts:
            return ""
        return (f'<div style="padding:0 14px 8px;"><span style="color:#ffb74d;">'
                f'⚠ {self._esc(self._EXT_NOTICE.format(ops=", ".join(exts)))}'
                f'</span></div>')

    def _clear_codegen_views(self):
        """Vacía .ci / .tm / ejecución antes de recompilar (evita mostrar datos viejos)."""
        self._ci_text.clear()
        self._tm_text.clear()
        self._tm_exec.clear()

    _NO_CODE_MSG = "No se generó código: corrija los errores"

    def _codegen_blocked(self, n_lex: int, n_syn: int, n_sem: int) -> bool:
        """Con errores léxicos, sintácticos o semánticos no se genera ni ejecuta
        código: las pestañas .ci / .tm / Ejecución muestran el aviso y el pipeline
        queda en error. Devuelve True si se bloqueó la generación."""
        if not (n_lex or n_syn or n_sem):
            return False
        detalle = (f"{n_lex} error(es) léxico(s), {n_syn} sintáctico(s), "
                   f"{n_sem} semántico(s)")
        html = (f'<html><body style="background:#0d1014;margin:0;padding:0;'
                f"font-family:'Menlo','SF Mono','Consolas',monospace;font-size:10pt;\">"
                f'{self._term_header("⚠ Sin código", "#f28b82")}'
                f'<div style="padding:4px 14px 14px;">'
                f'<span style="color:#f28b82;font-weight:700;">{self._NO_CODE_MSG}</span>'
                f'<br/><span style="color:#9d9d9d;">{detalle}</span></div></body></html>')
        for view in (self._ci_text, self._tm_text, self._tm_exec):
            view.setHtml(html)
        for i, name in ((9, "Cód. Intermedio"), (10, "Cód. TM"), (11, "Ejecución TM")):
            self._result_tabs.setTabText(i, name)
        for step in ("_pp_ci", "_pp_tm", "_pp_run"):
            self._set_pipeline_step(step, "err")
        self._console.error(f"{self._NO_CODE_MSG} ({detalle}).")
        self._set_status(f"● {self._NO_CODE_MSG}", "#f28b82")
        self._result_tabs.setCurrentIndex(9)
        return True

    def _run_intermediate_full(self):
        """Genera código intermedio + TM + ejecuta en el simulador (usado por Ejecutar)."""
        e = self._ed()
        if not e:
            return
        self._clear_codegen_views()      # nunca mostrar .ci/.tm/ejecución de otro fuente
        code = e.toPlainText().strip()
        if not code:
            self._console.warning("El editor está vacío."); return

        tokens, lex_errors = tokenize(code)
        parser = Parser(tokens)
        ast = parser.parse()

        analyzer = SemanticAnalyzer()
        annotated = analyzer.analyze(ast)

        if self._codegen_blocked(len(lex_errors), len(parser.errors),
                                 len(analyzer.errors)):
            return

        ci_gen = IntermediateGenerator()
        ci_lines = ci_gen.generate(annotated)
        ci_text = "\n".join(ci_lines)
        self._ci_text.setHtml(self._render_ci_html(ci_lines))
        self._result_tabs.setTabText(9, f"Cód. Intermedio  ({len(ci_lines)} líneas)")

        cg = CodeGenerator(analyzer.symbol_table)
        tm_lines = cg.generate(annotated)
        tm_text = "\n".join(tm_lines)
        exts = cg.extensions_used
        self._tm_text.setHtml(self._render_tm_html(tm_lines, exts))
        self._report_tm_mode(exts)
        self._result_tabs.setTabText(10, f"Cód. TM  ({len(tm_lines)} instrucciones)")

        fp = getattr(e, "file_path", None)
        tm_path = None
        ci_path = None
        if fp:
            base = os.path.splitext(fp)[0]
            tm_path = base + ".tm"
            ci_path = base + ".ci"
            try:
                with open(tm_path, "w", encoding="utf-8") as f:
                    f.write(tm_text)
                with open(ci_path, "w", encoding="utf-8") as f:
                    f.write(ci_text)
                self._console.ok(f"Archivos guardados: {os.path.basename(tm_path)}, "
                                 f"{os.path.basename(ci_path)}")
            except OSError as ex:
                self._console.warning(f"No se pudo guardar .tm/.ci: {ex}")

        # ── Ejecutar en simulador TM ──
        self._console.info("Ejecutando en simulador TM...")
        sim = TMSimulator()

        # Pedir entradas al usuario si el programa usa cin
        input_values = self._collect_inputs(annotated)

        result = sim.run(tm_text, input_values=input_values)

        self._tm_exec.setHtml(self._render_exec_html(result, input_values, exts))

        if result.error:
            self._console.error(f"TM: {result.error}")
            self._set_status("● Error en ejecución TM", "#f28b82")
            self._set_pipeline_step("_pp_ci", "ok")
            self._set_pipeline_step("_pp_tm", "ok")
            self._set_pipeline_step("_pp_run", "err")
        elif result.halted:
            self._console.ok(f"TM ejecutado correctamente — {result.steps} paso(s).")
            self._set_status("● Código TM generado y ejecutado ✔", "#81c784")
            self._set_pipeline_step("_pp_ci", "ok")
            self._set_pipeline_step("_pp_tm", "ok")
            self._set_pipeline_step("_pp_run", "ok")
        else:
            self._console.warning("El simulador TM terminó sin HALT.")
            self._set_status("● Código TM generado (sin HALT)", "#ffb74d")
            self._set_pipeline_step("_pp_ci", "ok")
            self._set_pipeline_step("_pp_tm", "ok")
            self._set_pipeline_step("_pp_run", "err")

        # Mostrar resultado
        self._result_tabs.setCurrentIndex(10)   # Cód. TM
        QTimer.singleShot(600, lambda: self._result_tabs.setCurrentIndex(11))  # Ejecución TM

    # ═══════════════════════════════════════════════════════════
    # RENDERIZADO HTML para Cód. Intermedio / Cód. TM / Ejecución
    # ═══════════════════════════════════════════════════════════

    @staticmethod
    @staticmethod
    @staticmethod
    def _esc(t: str) -> str:
        return str(t).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    @staticmethod
    def _term_header(title: str, accent: str, subtitle: str = "") -> str:
        from datetime import datetime
        ts = datetime.now().strftime("%H:%M:%S")
        sub = (f'&nbsp;&nbsp;&nbsp;<span style="color:#3a3a3a;font-size:8pt;">'
               f'{subtitle}</span>') if subtitle else ""
        return (
            f'<div style="padding:10px 14px 6px;">'
            f'<span style="color:#1e1e1e;font-size:7pt;">{"─" * 60}</span></div>'
            f'<div style="padding:2px 14px 8px;">'
            f'<span style="color:{accent};font-size:12pt;font-weight:700;">{title}</span>'
            f'&nbsp;&nbsp;&nbsp;<span style="color:#333;font-size:8.5pt;">{ts}</span>'
            f'{sub}</div>'
            f'<div style="padding:0 14px 10px;">'
            f'<span style="color:#1e1e1e;font-size:7pt;">{"─" * 60}</span></div>'
        )

    def _render_ci_html(self, ci_lines: list) -> str:
        kw_colors = {
            "READ":     "#569cd6",
            "WRITE":    "#4ec9b0",
            "IF_FALSE": "#f28b82",
            "GOTO":     "#dcdcaa",
            "CALL":     "#c586c0",
            "RETURN":   "#f28b82",
            "PARAM":    "#569cd6",
        }
        instr_count = sum(1 for ln in ci_lines if ln.strip() and not ln.strip().endswith(":"))
        header = self._term_header("⬡ Codigo Intermedio", "#7dd3fc",
                                   f"{instr_count} instrucciones")
        rows = []
        for i, raw in enumerate(ci_lines, 1):
            line = raw.strip()
            if not line:
                rows.append('<span style="color:#111;font-size:6pt;">&nbsp;</span><br/>')
                continue
            if line.endswith(":") and " " not in line:
                rows.append(
                    f'<span style="color:#333;font-size:9pt;">{i:3d}&nbsp;</span>'
                    f'<span style="color:#c586c0;font-weight:700;">'
                    f'{self._esc(line)}</span><br/>')
                continue
            parts = line.split(None, 1)
            first = parts[0]
            rest  = self._esc(parts[1]) if len(parts) > 1 else ""
            color = kw_colors.get(first, "#cccccc")
            if rest:
                rest = re.sub(r'\b(t\d+)\b',
                    r'<span style="color:#9cdcfe;">\1</span>', rest)
                rest = re.sub(r'(?<![a-zA-Z_])(-?\d+)(?![a-zA-Z_])',
                    r'<span style="color:#b5cea8;">\1</span>', rest)
            rows.append(
                f'<span style="color:#333;font-size:9pt;">{i:3d}&nbsp;</span>'
                f'<span style="color:{color};font-weight:700;">{self._esc(first)}</span>'
                + (f'<span style="color:#9d9d9d;"> {rest}</span>' if rest else "")
                + '<br/>')
        body = "".join(rows)
        return (
            f'<html><body style="background:#0d1014;margin:0;padding:0;'
            f"font-family:'Menlo','SF Mono','Consolas',monospace;"
            f'font-size:10pt;">'
            f'{header}'
            f'<div style="padding:4px 14px 14px;">{body}</div>'
            f'</body></html>'
        )

    def _render_tm_html(self, tm_lines: list, exts: list = ()) -> str:
        ro_ops  = {"ADD","SUB","MUL","DIV","MOD","IN","INF","OUT","OUTF","OUTC","OUTNL"}
        rm_ops  = {"LD","ST","LDA","LDC"}
        jmp_ops = {"JLT","JLE","JGT","JGE","JEQ","JNE"}
        instr_count = len([ln for ln in tm_lines if ln.strip()])
        header = self._term_header("⬡ Codigo TM — Tiny Machine", "#c586c0",
                                   f"{instr_count} instrucciones")
        header += self._ext_banner_html(exts)
        rows = []
        for raw in tm_lines:
            line = raw.strip()
            if not line:
                continue
            comment = ""
            if "* " in line:
                code_part, comment = line.split("* ", 1)
                comment = self._esc(comment.strip())
            else:
                code_part = line
            parts = code_part.strip().split(None, 2)
            if len(parts) >= 2:
                addr = self._esc(parts[0])
                op   = parts[1].strip()
                args = self._esc(parts[2].strip()) if len(parts) > 2 else ""
                if op == "HALT":
                    op_color = "#f28b82"
                elif op in ro_ops:
                    op_color = "#9cdcfe"
                elif op in jmp_ops:
                    op_color = "#dcdcaa"
                elif op in rm_ops:
                    op_color = "#4ec9b0"
                else:
                    op_color = "#cccccc"
                cmt = (f'<span style="color:#333;font-style:italic;">'
                       f'&nbsp;* {comment}</span>' if comment else "")
                rows.append(
                    f'<span style="color:#333;">{addr:>4}&nbsp;</span>'
                    f'<span style="color:{op_color};font-weight:700;">'
                    f'{self._esc(op)}</span>'
                    f'<span style="color:#9d9d9d;">&nbsp;{args}</span>'
                    f'{cmt}<br/>')
            else:
                rows.append(
                    f'<span style="color:#333;font-style:italic;">'
                    f'{self._esc(line)}</span><br/>')
        body = "".join(rows)
        return (
            f'<html><body style="background:#0d1014;margin:0;padding:0;'
            f"font-family:'Menlo','SF Mono','Consolas',monospace;"
            f'font-size:10pt;">'
            f'{header}'
            f'<div style="padding:4px 14px 14px;">{body}</div>'
            f'</body></html>'
        )

    def _render_exec_html(self, result, input_values: list, exts: list = ()) -> str:
        if result.error:
            accent, estado = "#f28b82", f"ERROR — {self._esc(result.error)}"
        elif result.halted:
            accent, estado = "#4ec9b0", "HALT — termino correctamente"
        else:
            accent, estado = "#dcdcaa", "Sin HALT — limite de pasos alcanzado"

        header = self._term_header("⬡ Ejecucion TM — Simulador", accent,
                                   f"{result.steps} pasos")
        header += self._ext_banner_html(exts)
        parts = []
        if input_values:
            vals = "  ".join(self._esc(str(v)) for v in input_values)
            parts.append(
                f'<span style="color:#555;font-size:9pt;">Entradas&nbsp;&nbsp;</span>'
                f'<span style="color:#9cdcfe;">{vals}</span><br/><br/>')
        if result.output:
            parts.append(
                f'<span style="color:#555;font-size:8.5pt;">{"─" * 40}</span><br/>')
            for line in result.output:
                is_echo = line.startswith("[Entrada]")
                color = "#444" if is_echo else "#b5cea8"
                parts.append(
                    f'<span style="color:{color};">{self._esc(line)}</span><br/>')
            parts.append(
                f'<span style="color:#555;font-size:8.5pt;">{"─" * 40}</span><br/><br/>')
        else:
            parts.append('<span style="color:#444;font-style:italic;">Sin salida.</span><br/>')
        parts.append(
            f'<span style="color:{accent};font-weight:700;">{estado}</span><br/>')
        body = "".join(parts)
        return (
            f'<html><body style="background:#0d1014;margin:0;padding:0;'
            f"font-family:'Menlo','SF Mono','Consolas',monospace;"
            f'font-size:10pt;">'
            f'{header}'
            f'<div style="padding:4px 14px 14px;">{body}</div>'
            f'</body></html>'
        )

    def _open_example(self, rel_path: str):
        """Abre un archivo de ejemplo, lo muestra en el editor y compila."""
        base = os.path.dirname(os.path.abspath(__file__))
        for root in [os.path.join(base, ".."), base]:
            full = os.path.normpath(os.path.join(root, rel_path))
            if os.path.exists(full):
                # Cerrar pestaña existente con el mismo archivo para forzar recarga
                for i in range(self._editor_tabs.count()):
                    w = self._editor_tabs.widget(i)
                    if hasattr(w, "file_path") and os.path.normpath(w.file_path or "") == full:
                        self._editor_tabs.removeTab(i)
                        break
                self._open_single_file(full)
                QTimer.singleShot(80, self.run_all)
                return
        self._console.warning(f"No se encontró el ejemplo: {rel_path}")

    def _collect_inputs(self, annotated) -> list:
        """Cuenta cuántos READ hay y pide los valores al usuario.

        Acepta enteros y decimales con punto (1.5): las variables float del
        programa los reciben en punto fijo (INF); las int los truncan (IN).
        """
        # Contar nodos ENTRADA en el árbol anotado
        count = 0
        destinos = []
        try:
            for n in annotated.walk():
                if n.node_type == "ENTRADA":
                    destinos += [f"{c.value} ({c.inferred_type})"
                                 for c in n.children if c.node_type == "ID"]
            count = sum(1 for n in annotated.walk() if n.node_type == "ENTRADA")
        except Exception:
            pass

        # Fallback: contar `cin` en el código fuente del editor actual
        if count == 0:
            e = self._ed()
            if e:
                src = e.toPlainText()
                count = len(re.findall(r'\bcin\b', src))

        if count == 0:
            return []

        dlg = _InputDialog(
            self, count,
            destinos if destinos else [],
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return [0] * count
        text = dlg.value()

        raw = re.split(r"[\s,;]+", text.strip())
        vals: list = []
        for token in raw:
            try:
                vals.append(int(token))
            except ValueError:
                try:
                    float(token)
                    vals.append(token)        # conserva los decimales (1.5)
                except ValueError:
                    vals.append(0)
        while len(vals) < count:
            vals.append(0)
        return vals

    @_guard("compilar todo")
    def run_all(self):
        """Compilar todo: léxico → sintáctico → semántico → TM → simulador."""
        self.run_lexer()
        self.run_parser()
        self.run_semantic()
        try:
            self._run_intermediate_full()
        except Exception as ex:
            self._console.error(
                f"Error en generación de código: {type(ex).__name__}: {ex}")

    def clear_all(self):
        self._lex_table.show_empty()
        self._lex_err_term.clear()
        self._syn_err_term.clear()
        self._ast_widget.clear()
        self._syn_text.clear()
        self._sem_tree.show_empty()
        self._sym_table_term.show_empty()
        self._sem_err_term.show_empty()
        self._ci_text.clear()
        self._tm_text.clear()
        self._tm_exec.clear()
        self._console.clear_log()
        self._console.info("Resultados limpiados.")
        self._lbl_tokens.setText("Tokens: —")
        self._lbl_chars.setText("")
        self._set_status("● Listo")
        self._last_ast = None
        self._last_sem = None
        self._last_sem_src = None
        e = self._ed()
        if e:
            e.clear_error_highlights()
        self._reset_tabs()
        self._set_phase_pill(self._phase_pill_lex, "idle")
        self._set_phase_pill(self._phase_pill_syn, "idle")
        self._set_phase_pill(self._phase_pill_sem, "idle")
        for attr in ("_pp_lex","_pp_syn","_pp_sem","_pp_ci","_pp_tm","_pp_run"):
            self._set_pipeline_step(attr, "idle")

    # ═══════════════════════════════════════════════════════════
    # TEMAS — selector visual minimalista
    # ═══════════════════════════════════════════════════════════

    def _apply_theme(self, key):
        ThemeManager.apply(key)
        self._settings.setValue("theme", key)
        self._console.info(f"Tema: {ThemeManager.label(key)}")

    def _show_theme_dialog(self):
        dlg = QDialog(self)
        dlg.setWindowTitle("Temas")
        dlg.setMinimumWidth(480)
        dlg.setMinimumHeight(420)

        main_layout = QVBoxLayout(dlg)
        main_layout.setContentsMargins(24, 24, 24, 20)
        main_layout.setSpacing(0)

        title = QLabel("Seleccionar tema")
        title.setStyleSheet("font-size:14pt;font-weight:700;margin-bottom:16px;")
        main_layout.addWidget(title)

        scroll = QScrollArea(); scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget(); scroll_layout = QVBoxLayout(content)
        scroll_layout.setSpacing(16)
        scroll.setWidget(content)
        main_layout.addWidget(scroll)

        groups = [
            ("Oscuros",  ["dark_pro","pure_black","cyber_blue","tokyo_night","catppuccin","monokai","nord","synthwave","midnight"]),
            ("Claros",   ["pure_white","light_pro"]),
            ("Clásicos", ["dracula","ocean","sunset","forest","neon","hacker"]),
        ]

        current = ThemeManager.current()

        for section_name, keys in groups:
            sec = QLabel(section_name.upper())
            sec.setStyleSheet(
                "font-size:8pt;font-weight:700;color:#666;"
                "letter-spacing:2px;margin-top:4px;margin-bottom:6px;"
            )
            scroll_layout.addWidget(sec)

            grid = QWidget(); gl = QGridLayout(grid); gl.setSpacing(8)
            for idx, key in enumerate(keys):
                btn = QPushButton()
                btn.setFixedHeight(56)
                bg     = ThemeManager.bg(key)
                accent = ThemeManager.accent(key)
                label  = ThemeManager.label(key)
                is_cur = (key == current)
                border = f"3px solid {accent}" if is_cur else f"1px solid #333"
                btn.setStyleSheet(f"""
                    QPushButton {{
                        background:{bg}; color:{accent};
                        border:{border}; border-radius:8px;
                        font-size:9.5pt; font-weight:600;
                        text-align:left; padding:0 14px;
                    }}
                    QPushButton:hover {{
                        border:2px solid {accent};
                    }}
                """)
                btn.setText(("● " if is_cur else "  ") + label)
                btn.clicked.connect(lambda _, k=key: (self._apply_theme(k), dlg.accept()))
                gl.addWidget(btn, idx // 2, idx % 2)
            scroll_layout.addWidget(grid)

        scroll_layout.addStretch()
        dlg.exec()

    # ═══════════════════════════════════════════════════════════
    # PALETA DE COMANDOS
    # ═══════════════════════════════════════════════════════════

    def _show_command_palette(self):
        commands = [
            # (label, atajo, callback)
            ("Nuevo archivo",           "Ctrl+N",       self.new_file),
            ("Abrir archivo…",          "Ctrl+O",       self.open_file),
            ("Guardar",                 "Ctrl+S",       self.save_file),
            ("Guardar como…",           "Ctrl+Shift+S", self.save_as_file),
            ("Exportar como…",          "Ctrl+E",       self.export_as),
            ("Abrir PDF…",              "",             self.open_pdf),
            ("Cerrar pestaña",          "Ctrl+W",
             lambda: self._close_tab(self._editor_tabs.currentIndex())),
            ("Análisis léxico",         "F5",           self.run_lexer),
            ("Análisis sintáctico",     "F6",           self.run_parser),
            ("Análisis semántico",      "",             self.run_semantic),
            ("Código intermedio",       "",             self.run_intermediate),
            ("Compilar todo",           "F7",           self.run_all),
            ("Limpiar resultados",      "",             self.clear_all),
            ("Buscar en editor",        "Ctrl+F",       self._find),
            ("Buscar y Reemplazar",     "Ctrl+H",       lambda: self._show_find_replace(replace_mode=True)),
            ("Exportar AST como .txt",  "Ctrl+Shift+E", self.export_ast),
            ("Exportar reporte semántico…", "Ctrl+Alt+E", self.export_semantic),
            ("Zoom +",                 "Ctrl++",
             lambda: self._ed() and self._ed().zoomIn(2)),
            ("Zoom -",                  "Ctrl+-",
             lambda: self._ed() and self._ed().zoomOut(2)),
            ("Zoom reset",              "Ctrl+0",       self._zoom_reset),
            ("Seleccionar tema…",       "",             self._show_theme_dialog),
            ("Acerca de / Desarrolladores", "",         self._show_about),
            ("Salir",                   "Ctrl+Q",       self.close),
        ]
        # Agregar temas directamente
        for key in ["dark_pro","pure_black","pure_white","light_pro",
                    "cyber_blue","tokyo_night","catppuccin","monokai","nord",
                    "dracula","ocean","sunset","forest","neon","hacker"]:
            from ui.themes import ThemeManager as TM
            commands.append((
                f"Tema: {TM.label(key)}", "",
                lambda _, k=key: self._apply_theme(k)
            ))

        commands += [
            ("Ir a línea…",        "Ctrl+G",       self._goto_line),
            ("Atajos de teclado",  "Ctrl+K Ctrl+S",self._show_shortcuts_dialog),
            ("Reabrir pestaña cerrada", "Ctrl+Shift+T", self._reopen_closed_tab),
        ]

        palette = CommandPalette(commands, parent=self)
        palette.exec()

    def _zoom_reset(self):
        e = self._ed()
        if not e:
            return
        e.setFont(
            __import__("PyQt6.QtGui", fromlist=["QFont"]).QFont(
                "Menlo" if __import__("sys").platform == "darwin" else "Consolas", 12
            )
        )

    # ═══════════════════════════════════════════════════════════
    # BUSCAR
    # ═══════════════════════════════════════════════════════════

    def _find(self):
        self._show_find_replace(replace_mode=False)

    def _show_find_replace(self, replace_mode=False):
        """Panel flotante de Buscar & Reemplazar estilo VS Code."""
        e = self._ed()
        if not e:
            return

        dlg = QDialog(self)
        dlg.setWindowTitle("Buscar y Reemplazar" if replace_mode else "Buscar")
        dlg.setFixedWidth(480)
        dlg.setWindowFlags(
            Qt.WindowType.Dialog |
            Qt.WindowType.FramelessWindowHint
        )
        dlg.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        outer = QVBoxLayout(dlg)
        outer.setContentsMargins(0, 0, 0, 0)

        card = QWidget()
        card.setObjectName("FindCard")
        card.setStyleSheet("""
            QWidget#FindCard {
                background:#1e1e1e;
                border:1px solid #3a3a3a;
                border-radius:10px;
            }
        """)
        cl = QVBoxLayout(card)
        cl.setContentsMargins(16, 12, 16, 14)
        cl.setSpacing(8)

        _input_style = """
            QLineEdit {
                background:#252525; color:#d4d4d4;
                border:1px solid #3a3a3a; border-radius:5px;
                padding:6px 10px; font-size:10pt;
                font-family:'Menlo','Consolas',monospace;
            }
            QLineEdit:focus { border-color:#569cd6; }
        """
        _btn_style = lambda bg, fg: f"""
            QPushButton {{
                background:{bg}; color:{fg};
                border:none; border-radius:5px;
                padding:5px 14px; font-size:9pt; font-weight:600;
            }}
            QPushButton:hover {{ background:{bg}dd; }}
        """

        # ── Buscar ──
        find_row = QWidget(); fl = QHBoxLayout(find_row); fl.setContentsMargins(0,0,0,0); fl.setSpacing(6)
        find_input = QLineEdit(); find_input.setPlaceholderText("Buscar…"); find_input.setStyleSheet(_input_style)
        lbl_find = QLabel("Buscar"); lbl_find.setStyleSheet("color:#666;font-size:8.5pt;min-width:64px;")
        fl.addWidget(lbl_find); fl.addWidget(find_input)
        cl.addWidget(find_row)

        # ── Reemplazar ──
        repl_row = QWidget(); rl2 = QHBoxLayout(repl_row); rl2.setContentsMargins(0,0,0,0); rl2.setSpacing(6)
        repl_input = QLineEdit(); repl_input.setPlaceholderText("Reemplazar…"); repl_input.setStyleSheet(_input_style)
        lbl_repl = QLabel("Reemplazar"); lbl_repl.setStyleSheet("color:#666;font-size:8.5pt;min-width:64px;")
        rl2.addWidget(lbl_repl); rl2.addWidget(repl_input)
        repl_row.setVisible(replace_mode)
        cl.addWidget(repl_row)

        # ── Resultado ──
        result_lbl = QLabel(""); result_lbl.setStyleSheet("color:#666;font-size:8.5pt;padding:2px 0;")
        cl.addWidget(result_lbl)

        # ── Botones ──
        btn_row = QWidget(); brl = QHBoxLayout(btn_row); brl.setContentsMargins(0,0,0,0); brl.setSpacing(6)

        btn_prev   = QPushButton("↑ Anterior"); btn_prev.setStyleSheet(_btn_style("#2d2d2d","#ccc"))
        btn_next   = QPushButton("↓ Siguiente"); btn_next.setStyleSheet(_btn_style("#2d2d2d","#ccc"))
        btn_repl   = QPushButton("Reemplazar"); btn_repl.setStyleSheet(_btn_style("#1c4a6e","#7dd3fc"))
        btn_replall= QPushButton("Reemplazar todo"); btn_replall.setStyleSheet(_btn_style("#1c3a1e","#81c784"))
        btn_close  = QPushButton("✕"); btn_close.setStyleSheet(_btn_style("#2d2d2d","#888"))
        btn_close.setFixedWidth(30)

        btn_repl.setVisible(replace_mode)
        btn_replall.setVisible(replace_mode)

        brl.addWidget(btn_prev); brl.addWidget(btn_next)
        if replace_mode:
            brl.addWidget(btn_repl); brl.addWidget(btn_replall)
        brl.addStretch(); brl.addWidget(btn_close)
        cl.addWidget(btn_row)

        # ── Toggle reemplazar ──
        if not replace_mode:
            toggle = QPushButton("▸ Mostrar reemplazar")
            toggle.setStyleSheet("QPushButton{background:transparent;color:#555;border:none;font-size:8pt;text-align:left;}")
            toggle.clicked.connect(lambda: (dlg.accept(), self._show_find_replace(replace_mode=True)))
            cl.addWidget(toggle)

        outer.addWidget(card)

        # ── Lógica ──
        def _do_find(forward=True):
            txt = find_input.text()
            if not txt:
                result_lbl.setText(""); return
            from PyQt6.QtGui import QTextDocument
            flags = QTextDocument.FindFlag(0)
            if not forward:
                flags |= QTextDocument.FindFlag.FindBackward
            found = e.find(txt, flags)
            if not found:
                # wrap around
                cur = e.textCursor()
                cur.movePosition(
                    QTextCursor.MoveOperation.Start if forward
                    else QTextCursor.MoveOperation.End
                )
                e.setTextCursor(cur)
                found = e.find(txt, flags)
            result_lbl.setText("✔ Encontrado" if found else "✖ No encontrado")
            result_lbl.setStyleSheet(f"color:{'#81c784' if found else '#f28b82'};font-size:8.5pt;")

        def _do_replace():
            txt = find_input.text(); rep = repl_input.text()
            if not txt: return
            cur = e.textCursor()
            if cur.hasSelection() and cur.selectedText() == txt:
                cur.insertText(rep)
            _do_find(forward=True)

        def _do_replace_all():
            txt = find_input.text(); rep = repl_input.text()
            if not txt: return
            content = e.toPlainText()
            count   = content.count(txt)
            if count:
                e.setPlainText(content.replace(txt, rep))
                result_lbl.setText(f"✔ {count} reemplazo(s) realizados")
                result_lbl.setStyleSheet("color:#81c784;font-size:8.5pt;")
            else:
                result_lbl.setText("✖ Texto no encontrado")
                result_lbl.setStyleSheet("color:#f28b82;font-size:8.5pt;")

        btn_next.clicked.connect(lambda: _do_find(True))
        btn_prev.clicked.connect(lambda: _do_find(False))
        btn_repl.clicked.connect(_do_replace)
        btn_replall.clicked.connect(_do_replace_all)
        btn_close.clicked.connect(dlg.accept)
        find_input.returnPressed.connect(lambda: _do_find(True))

        # Posicionar arriba a la derecha del editor
        if self.parent():
            pg = self.geometry()
            dlg.move(pg.x() + pg.width() - 520, pg.y() + 80)
        else:
            dlg.move(self.x() + self.width() - 520, self.y() + 80)

        find_input.setFocus()
        dlg.exec()

    # ═══════════════════════════════════════════════════════════
    # ACERCA DE — diseño moderno
    # ═══════════════════════════════════════════════════════════

    def _show_about(self):
        dlg = QDialog(self)
        dlg.setWindowTitle("Acerca de")
        dlg.setFixedSize(420, 460)

        layout = QVBoxLayout(dlg)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # Header de color
        accent = ThemeManager.accent(ThemeManager.current())
        header = QWidget()
        header.setFixedHeight(120)
        header.setStyleSheet(f"background:{accent};")
        hl = QVBoxLayout(header)
        hl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hl.setSpacing(4)

        logo = QLabel("⟨/⟩")
        logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        logo.setStyleSheet("color:white;font-size:28pt;font-weight:300;")

        name = QLabel("IDE Compiladores")
        name.setAlignment(Qt.AlignmentFlag.AlignCenter)
        name.setStyleSheet("color:white;font-size:14pt;font-weight:700;")

        hl.addWidget(logo); hl.addWidget(name)
        layout.addWidget(header)

        # Cuerpo
        body = QWidget()
        body.setStyleSheet("background:transparent;")
        bl   = QVBoxLayout(body)
        bl.setContentsMargins(32, 24, 32, 24)
        bl.setSpacing(6)

        def row(left, right, left_color="#888", right_color=None):
            rw = QWidget(); rl = QHBoxLayout(rw); rl.setContentsMargins(0,0,0,0)
            ll = QLabel(left);  ll.setStyleSheet(f"color:{left_color};font-size:9pt;")
            rl.addWidget(ll)
            rl.addStretch()
            lr = QLabel(right)
            if right_color:
                lr.setStyleSheet(f"color:{right_color};font-size:9pt;font-weight:600;")
            else:
                lr.setStyleSheet("font-size:9pt;font-weight:600;")
            rl.addWidget(lr)
            return rw

        def divider():
            f = QFrame(); f.setFrameShape(QFrame.Shape.HLine)
            f.setStyleSheet("color:#2a2a2a;margin:8px 0;")
            return f

        bl.addWidget(row("Versión", "2.1"))
        bl.addWidget(row("Fase", "Análisis Léxico & Sintáctico"))
        bl.addWidget(row("Entorno", "Python (venv activo)" if _IN_VENV else "Python",
                         right_color="#22c55e" if _IN_VENV else None))
        bl.addWidget(divider())

        dev1_w = QWidget(); d1l = QVBoxLayout(dev1_w); d1l.setContentsMargins(0,0,0,0); d1l.setSpacing(2)
        n1 = QLabel("Jesus Abraham Robledo Lopez")
        n1.setStyleSheet(f"color:{accent};font-size:10.5pt;font-weight:700;")
        i1 = QLabel("ID: 284745"); i1.setStyleSheet("color:#666;font-size:8.5pt;")
        d1l.addWidget(n1); d1l.addWidget(i1)
        bl.addWidget(dev1_w)
        bl.addSpacing(8)

        dev2_w = QWidget(); d2l = QVBoxLayout(dev2_w); d2l.setContentsMargins(0,0,0,0); d2l.setSpacing(2)
        n2 = QLabel("Edgar Alejandro Cedeño Suarez")
        n2.setStyleSheet(f"color:{accent};font-size:10.5pt;font-weight:700;")
        i2 = QLabel("ID: 262728"); i2.setStyleSheet("color:#666;font-size:8.5pt;")
        d2l.addWidget(n2); d2l.addWidget(i2)
        bl.addWidget(dev2_w)

        bl.addWidget(divider())
        close_btn = QPushButton("Cerrar")
        close_btn.setFixedHeight(36)
        close_btn.clicked.connect(dlg.accept)
        bl.addWidget(close_btn)

        layout.addWidget(body)
        dlg.exec()

    # ═══════════════════════════════════════════════════════════
    # HELPERS
    # ═══════════════════════════════════════════════════════════

    # ═══════════════════════════════════════════════════════════
    # IR A LÍNEA
    # ═══════════════════════════════════════════════════════════

    def _goto_line(self):
        e = self._ed()
        if not e:
            return
        max_ln = e.document().blockCount()
        ln, ok = QInputDialog.getInt(
            self, "Ir a línea", f"Número de línea (1 – {max_ln}):",
            self._ed().textCursor().blockNumber() + 1, 1, max_ln
        )
        if ok:
            cur = e.textCursor()
            cur.movePosition(QTextCursor.MoveOperation.Start)
            for _ in range(ln - 1):
                cur.movePosition(QTextCursor.MoveOperation.Down)
            cur.movePosition(QTextCursor.MoveOperation.StartOfLine)
            e.setTextCursor(cur)
            e.centerCursor()
            e.setFocus()

    # ═══════════════════════════════════════════════════════════
    # REABRIR PESTAÑA CERRADA (Ctrl+Shift+T)
    # ═══════════════════════════════════════════════════════════

    def _reopen_closed_tab(self):
        if not self._closed_tabs:
            return
        data = self._closed_tabs.pop()
        e = CodeEditor()
        e.setPlainText(data["content"])
        if data.get("file_path"):
            e.file_path = data["file_path"]
        e.cursorPositionChanged.connect(self._update_cursor)
        e.file_modified.connect(lambda: self._mark_tab_modified(e))
        idx = self._editor_tabs.addTab(e, data["title"])
        self._editor_tabs.setCurrentIndex(idx)
        self._set_tab_icon(idx, data.get("file_path", ""))

    # ═══════════════════════════════════════════════════════════
    # INDICADOR DE ARCHIVO MODIFICADO EN PESTAÑA
    # ═══════════════════════════════════════════════════════════

    def _mark_tab_modified(self, editor: CodeEditor):
        for i in range(self._editor_tabs.count()):
            if self._editor_tabs.widget(i) is editor:
                title = self._editor_tabs.tabText(i)
                if not title.startswith("·"):
                    self._editor_tabs.setTabText(i, "· " + title)
                break

    def _mark_tab_saved(self, index: int):
        title = self._editor_tabs.tabText(index)
        if title.startswith("· "):
            self._editor_tabs.setTabText(index, title[2:])

    # ═══════════════════════════════════════════════════════════
    # DRAG & DROP de archivos sobre la ventana
    # ═══════════════════════════════════════════════════════════

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event):
        if event.mimeData().hasUrls():
            for url in event.mimeData().urls():
                path = url.toLocalFile()
                if path:
                    self.open_file(path)
            event.acceptProposedAction()
        else:
            super().dropEvent(event)

    # ═══════════════════════════════════════════════════════════
    # DIÁLOGO DE ATAJOS DE TECLADO
    # ═══════════════════════════════════════════════════════════

    def _show_shortcuts_dialog(self):
        dlg = QDialog(self)
        dlg.setWindowTitle("Atajos de teclado")
        dlg.setMinimumWidth(560)
        dlg.setMinimumHeight(520)

        layout = QVBoxLayout(dlg)
        layout.setContentsMargins(28, 24, 28, 20)
        layout.setSpacing(0)

        title = QLabel("Atajos de teclado")
        title.setStyleSheet("font-size:14pt;font-weight:700;margin-bottom:14px;")
        layout.addWidget(title)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        cl = QVBoxLayout(content)
        cl.setSpacing(2)
        scroll.setWidget(content)
        layout.addWidget(scroll)

        groups = [
            ("Archivo", [
                ("Ctrl+N",         "Nuevo archivo"),
                ("Ctrl+O",         "Abrir archivo"),
                ("Ctrl+S",         "Guardar"),
                ("Ctrl+Shift+S",   "Guardar como"),
                ("Ctrl+E",         "Exportar como"),
                ("Ctrl+W",         "Cerrar pestaña"),
                ("Ctrl+Shift+T",   "Reabrir pestaña cerrada"),
                ("Ctrl+Q",         "Salir"),
            ]),
            ("Editar", [
                ("Ctrl+Z",         "Deshacer"),
                ("Ctrl+Y",         "Rehacer"),
                ("Ctrl+X",         "Cortar"),
                ("Ctrl+C",         "Copiar"),
                ("Ctrl+V",         "Pegar"),
                ("Ctrl+A",         "Seleccionar todo"),
                ("Ctrl+F",         "Buscar"),
                ("Ctrl+D",         "Duplicar línea"),
                ("Ctrl+/",         "Comentar / descomentar"),
                ("Ctrl+Shift+K",   "Eliminar línea"),
                ("Alt+↑",          "Mover línea arriba"),
                ("Alt+↓",          "Mover línea abajo"),
                ("Tab",            "Indentar (4 espacios)"),
                ("Shift+Tab",      "Des-indentar"),
            ]),
            ("Ver", [
                ("Ctrl+G",         "Ir a línea"),
                ("Ctrl++",         "Zoom +"),
                ("Ctrl+-",         "Zoom -"),
                ("Ctrl+0",         "Zoom reset"),
                ("Ctrl+Shift+P",   "Paleta de comandos"),
                ("Ctrl+K Ctrl+S",  "Ver atajos"),
            ]),
            ("Analizar", [
                ("F5",             "Análisis léxico"),
                ("F6",             "Análisis sintáctico"),
                ("F7",             "Compilar todo"),
            ]),
            ("Editor", [
                ("Ctrl+Rueda",     "Zoom con mouse"),
                ("Drag & Drop",    "Arrastra archivos al editor"),
                ("Click derecho",  "Menú contextual del editor"),
            ]),
        ]

        for group_name, shortcuts in groups:
            sec = QLabel(group_name.upper())
            sec.setStyleSheet(
                "font-size:7.5pt;font-weight:700;color:#555;"
                "letter-spacing:2px;padding-top:14px;padding-bottom:4px;"
            )
            cl.addWidget(sec)

            for keys, desc in shortcuts:
                row = QWidget()
                rl  = QHBoxLayout(row)
                rl.setContentsMargins(0, 3, 0, 3)
                rl.setSpacing(12)

                key_lbl = QLabel(keys)
                key_lbl.setStyleSheet(
                    "background:#2a2a2a;color:#c0c0c0;border-radius:4px;"
                    "padding:3px 10px;font-family:monospace;font-size:9pt;"
                    "font-weight:600;min-width:140px;"
                )
                key_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
                key_lbl.setFixedWidth(160)

                desc_lbl = QLabel(desc)
                desc_lbl.setStyleSheet("font-size:9.5pt;")

                rl.addWidget(key_lbl)
                rl.addWidget(desc_lbl)
                rl.addStretch()
                cl.addWidget(row)

        cl.addStretch()

        close_btn = QPushButton("Cerrar")
        close_btn.setFixedHeight(36)
        close_btn.clicked.connect(dlg.accept)
        layout.addSpacing(12)
        layout.addWidget(close_btn)
        dlg.exec()

    @staticmethod
    def _cell(text, center=False, err=False):
        item = QTableWidgetItem(text)
        if center:
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        if err:
            item.setForeground(QColor("#f48771"))
        return item

    def closeEvent(self, event):
        self._settings.setValue("geometry", self.saveGeometry())
        super().closeEvent(event)
