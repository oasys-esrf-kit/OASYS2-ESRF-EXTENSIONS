"""Run one surface calculation at a time and notify its widget on the Qt thread."""

from concurrent.futures import ThreadPoolExecutor

from AnyQt.QtCore import QObject, Signal
from orangewidget.utils.concurrent import FutureWatcher


class SurfaceCalculation(QObject):
    finished = Signal(object)

    def __init__(self, parent):
        super().__init__(parent)
        self._executor = ThreadPoolExecutor(max_workers=1)
        self._watcher = None
        self._obsolete = False

    @property
    def running(self):
        return self._watcher is not None

    def start(self, function, *args):
        future = self._executor.submit(function, *args)
        self._obsolete = False
        self._watcher = FutureWatcher(parent=self)
        self._watcher.done.connect(self._finished)
        self._watcher.setFuture(future)

    def invalidate(self):
        """Ignore the result while keeping the worker occupied until it finishes."""
        self._obsolete = True

    def _finished(self, future):
        self._watcher.deleteLater()
        self._watcher = None
        self.finished.emit(None if self._obsolete else future)

    def shutdown(self):
        if self._watcher is not None:
            self._watcher.done.disconnect(self._finished)
            self._watcher.deleteLater()
            self._watcher = None
        self._executor.shutdown(wait=False, cancel_futures=True)
