from PySide6.QtCore import QRegularExpression, Qt
from PySide6.QtGui import QRegularExpressionValidator
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
)

from app.i18n import tr
from app.models.user import ROLE_LABELS
from app.services.user_service import (
    AUTH_LOCKED,
    AUTH_NEEDS_SETUP,
    AUTH_NO_PIN,
    AUTH_OK,
    UserService,
)
from app.utils.pin import PIN_MAX_LENGTH, PIN_MIN_LENGTH


def _pin_edit(placeholder):
    edit = QLineEdit()
    edit.setEchoMode(QLineEdit.Password)
    edit.setMaxLength(PIN_MAX_LENGTH)
    edit.setPlaceholderText(placeholder)
    edit.setValidator(
        QRegularExpressionValidator(
            QRegularExpression(rf"\d{{0,{PIN_MAX_LENGTH}}}")
        )
    )
    return edit


class LoginDialog(QDialog):
    """Xodim tanlash + PIN. Bekor qilish (Esc, "Chiqish", oynani
    yopish) — HECH QACHON kirish emas: dastur ochilishida bu dasturdan
    chiqishni, xodim almashtirishda esa joriy xodimda qolishni
    bildiradi (MainWindow hal qiladi)."""

    def __init__(self, users, parent=None, cancel_text=None):
        super().__init__(parent)

        self.setWindowTitle(tr("Kirish"))
        self.setMinimumWidth(360)

        self._user = None

        layout = QVBoxLayout(self)

        title = QLabel(tr("Hozir kim ishlayapti?"))
        title.setObjectName("sectionTitle")

        self.users_list = QListWidget()

        for user in users:
            role_label = ROLE_LABELS.get(user.role, user.role)
            item = QListWidgetItem(f"{user.full_name} — {role_label}")
            item.setData(Qt.UserRole, user)
            self.users_list.addItem(item)

        self.pin_edit = _pin_edit(tr("PIN ({0}–{1} raqam)").format(PIN_MIN_LENGTH, PIN_MAX_LENGTH))
        self.new_pin_repeat_edit = _pin_edit(tr("PIN'ni takrorlang"))

        self.hint_label = QLabel("")
        self.hint_label.setWordWrap(True)

        self.error_label = QLabel("")
        self.error_label.setObjectName("statValueDanger")
        self.error_label.setWordWrap(True)

        self.login_button = QPushButton(tr("Kirish"))
        self.login_button.setDefault(True)
        self.login_button.clicked.connect(self.try_login)

        self.cancel_button = QPushButton(cancel_text or tr("Chiqish"))
        self.cancel_button.clicked.connect(self.reject)

        buttons = QHBoxLayout()
        buttons.addWidget(self.cancel_button)
        buttons.addStretch(1)
        buttons.addWidget(self.login_button)

        layout.addWidget(title)
        layout.addWidget(self.users_list)
        layout.addWidget(self.hint_label)
        layout.addWidget(self.pin_edit)
        layout.addWidget(self.new_pin_repeat_edit)
        layout.addWidget(self.error_label)
        layout.addLayout(buttons)

        self.users_list.currentItemChanged.connect(self._on_user_changed)
        self.pin_edit.returnPressed.connect(self.try_login)
        self.new_pin_repeat_edit.returnPressed.connect(self.try_login)

        if self.users_list.count() > 0:
            self.users_list.setCurrentRow(0)

        self._on_user_changed()

    def _selected_user(self):
        item = self.users_list.currentItem()
        return item.data(Qt.UserRole) if item is not None else None

    def _on_user_changed(self, *_args):
        user = self._selected_user()
        self.error_label.setText("")
        self.pin_edit.clear()
        self.new_pin_repeat_edit.clear()

        state = UserService.login_state(user) if user else AUTH_NO_PIN
        self._state = state

        if state == AUTH_NEEDS_SETUP:
            self.hint_label.setText(
                tr(
                    "Bu Administratorda hali PIN yo'q. Yangi PIN o'ylab "
                    "toping va ikki marta kiriting."
                )
            )
            self.pin_edit.setPlaceholderText(tr("Yangi PIN"))
            self.pin_edit.setEnabled(True)
            self.new_pin_repeat_edit.setVisible(True)
            self.login_button.setEnabled(True)
        elif state == AUTH_NO_PIN:
            self.hint_label.setText(
                tr(
                    "Bu xodimda PIN o'rnatilmagan. Administrator "
                    "\"Xodimlar\" bo'limida PIN o'rnatsin."
                )
            )
            self.pin_edit.setEnabled(False)
            self.new_pin_repeat_edit.setVisible(False)
            self.login_button.setEnabled(False)
        else:
            self.hint_label.setText(tr("PIN kodni kiriting."))
            self.pin_edit.setPlaceholderText(
                tr("PIN ({0}–{1} raqam)").format(
                    PIN_MIN_LENGTH, PIN_MAX_LENGTH
                )
            )
            self.pin_edit.setEnabled(True)
            self.new_pin_repeat_edit.setVisible(False)
            self.login_button.setEnabled(True)

        self.pin_edit.setFocus()

    def try_login(self):
        user = self._selected_user()

        if user is None or not self.login_button.isEnabled():
            return

        pin = self.pin_edit.text()

        if self._state == AUTH_NEEDS_SETUP:
            if pin != self.new_pin_repeat_edit.text():
                self.error_label.setText(tr("Ikki PIN bir xil emas."))
                return

            try:
                self._user = UserService.setup_first_pin(user.id, pin)
            except ValueError as error:
                self.error_label.setText(str(error))
                return

            self.accept()
            return

        result, authed_user, locked_left = UserService.authenticate(
            user.id, pin
        )

        if result == AUTH_OK:
            self._user = authed_user
            self.accept()
            return

        self.pin_edit.clear()

        if result == AUTH_LOCKED:
            self.error_label.setText(
                tr(
                    "Ko'p marta noto'g'ri PIN. {0} soniyadan keyin "
                    "qayta urinib ko'ring."
                ).format(locked_left)
            )
        else:
            self.error_label.setText(tr("PIN noto'g'ri."))

    def get_selected_user(self):
        return self._user
