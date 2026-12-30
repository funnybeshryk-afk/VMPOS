from PySide6.QtCore import QRegularExpression
from PySide6.QtGui import QRegularExpressionValidator
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
)

from app.models.user import ROLE_ADMIN, ROLE_CASHIER, ROLE_LABELS
from app.i18n import tr
from app.utils.pin import PIN_MAX_LENGTH, validate_pin


class UserDialog(QDialog):
    def __init__(self, user=None, parent=None):
        super().__init__(parent)

        self.setWindowTitle(tr("Foydalanuvchi"))
        self.setMinimumWidth(320)

        layout = QFormLayout(self)

        self.full_name_edit = QLineEdit()

        self.role_combo = QComboBox()
        self.role_combo.addItem(ROLE_LABELS[ROLE_ADMIN], ROLE_ADMIN)
        self.role_combo.addItem(
            ROLE_LABELS[ROLE_CASHIER], ROLE_CASHIER
        )

        selected_role = user.role if user else ROLE_CASHIER
        role_index = self.role_combo.findData(selected_role)

        if role_index >= 0:
            self.role_combo.setCurrentIndex(role_index)

        if user:
            self.full_name_edit.setText(user.full_name or "")

        self._is_new = user is None

        self.pin_edit = QLineEdit()
        self.pin_repeat_edit = QLineEdit()

        for edit in (self.pin_edit, self.pin_repeat_edit):
            edit.setEchoMode(QLineEdit.Password)
            edit.setMaxLength(PIN_MAX_LENGTH)
            edit.setValidator(
                QRegularExpressionValidator(
                    QRegularExpression(rf"\d{{0,{PIN_MAX_LENGTH}}}")
                )
            )

        layout.addRow(tr("F.I.Sh.:"), self.full_name_edit)
        layout.addRow(tr("Rol:"), self.role_combo)
        layout.addRow(tr("PIN:"), self.pin_edit)
        layout.addRow(tr("PIN (takror):"), self.pin_repeat_edit)

        if self._is_new:
            pin_hint = tr("4–8 raqam. Xodim har kirishda shu PIN'ni teradi.")
        elif user.pin_hash:
            pin_hint = tr("PIN o'rnatilgan. O'zgartirish uchun yangisini kiriting.")
        else:
            pin_hint = tr("PIN o'rnatilmagan — xodim kira olmaydi. PIN kiriting.")

        hint_label = QLabel(pin_hint)
        hint_label.setWordWrap(True)
        layout.addRow("", hint_label)

        buttons = QDialogButtonBox(
            QDialogButtonBox.Save | QDialogButtonBox.Cancel
        )

        buttons.accepted.connect(self._validate_and_accept)
        buttons.rejected.connect(self.reject)

        layout.addRow(buttons)

    def _validate_and_accept(self):
        pin = self.pin_edit.text().strip()

        if pin or self._is_new:
            try:
                validate_pin(pin)
            except ValueError as error:
                QMessageBox.warning(self, tr("Diqqat"), str(error))
                return

            if pin != self.pin_repeat_edit.text().strip():
                QMessageBox.warning(
                    self, tr("Diqqat"), tr("Ikki PIN bir xil emas.")
                )
                return

        self.accept()

    def get_data(self):
        return {
            "full_name": self.full_name_edit.text().strip(),
            "role": self.role_combo.currentData(),
            # Bo'sh — tahrirda PIN o'zgarmaydi.
            "pin": self.pin_edit.text().strip(),
        }
