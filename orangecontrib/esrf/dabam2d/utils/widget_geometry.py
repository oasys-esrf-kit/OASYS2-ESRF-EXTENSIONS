"""Default window geometry for the DABAM2D widget category."""

from AnyQt.QtCore import QSize, Qt
from AnyQt.QtWidgets import QWIDGETSIZE_MAX


class Dabam2DWindowGeometry:
    """Open at a screen-aware size and preserve usable saved sizes."""

    settings_version = 2
    _limit_window_width = True

    def __init__(self):
        super().__init__()
        available = self.screen().availableGeometry()
        self._opening_size = QSize(
            min(round(available.width() * 0.98), 1320),
            min(round(available.height() * 0.95), 720),
        )
        self.setMaximumSize(
            self._opening_size.width() if self._limit_window_width else QWIDGETSIZE_MAX,
            self._opening_size.height(),
        )
        self.resize(self._opening_size)

    def restoreGeometry(self, geometry):
        if not super().restoreGeometry(geometry):
            return False

        # A saved maximized or full-screen state can bypass the height cap.
        expanded = Qt.WindowMaximized | Qt.WindowFullScreen
        if self.windowState() & expanded:
            self.setWindowState(self.windowState() & ~expanded)
            self.resize(self._opening_size)
            return True

        # The scroll areas can shrink to a cramped layout minimum.
        # Use a higher threshold only when deciding whether to reuse a saved size.
        minimum = self.minimumSizeHint()
        preferred = self.sizeHint().boundedTo(self._opening_size)
        restore_floor = (minimum + preferred) / 2
        if self.width() < restore_floor.width() or self.height() < restore_floor.height():
            self.resize(self._opening_size)
        return True

    @classmethod
    def migrate_settings(cls, settings, version):
        super().migrate_settings(settings, version)
        if version < 2:
            settings["savedWidgetGeometry"] = None
