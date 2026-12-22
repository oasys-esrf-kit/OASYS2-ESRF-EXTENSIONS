from AnyQt.QtCore import QSize, Qt
from AnyQt.QtWidgets import QApplication, QLayout
from orangewidget.tests.base import WidgetTest

from orangecontrib.esrf.dabam2d.widgets.extension.ow_catalog_browser import OWDabam2DCatalogBrowser
from orangecontrib.esrf.dabam2d.widgets.extension.ow_surface_file_reader import OWDabam2DSurfaceFileReader


class WindowGeometryTests(WidgetTest):
    def show_reader(self, reader):
        reader.show()
        QApplication.processEvents()

    def test_catalog_browser_can_grow_horizontally(self):
        browser = self.create_widget(OWDabam2DCatalogBrowser)
        available = browser.screen().availableGeometry()
        opening_size = QSize(
            min(round(available.width() * 0.98), 1320),
            min(round(available.height() * 0.95), 720),
        )
        self.assertEqual(browser.size(), opening_size)

        browser.resize(opening_size + QSize(100, 100))
        self.assertEqual(browser.size(), opening_size + QSize(100, 0))

        browser.layout().setSizeConstraint(QLayout.SetNoConstraint)
        browser.setMinimumSize(0, 0)
        browser.resize(100, 100)
        restored = self.create_widget(OWDabam2DCatalogBrowser)
        self.assertTrue(restored.restoreGeometryAndLayoutState(browser.saveGeometryAndLayoutState()))
        self.assertEqual(restored.size(), opening_size)

    def test_open_at_cap_and_restore_smaller_window(self):
        reader = self.create_widget(OWDabam2DSurfaceFileReader)
        self.show_reader(reader)
        available = reader.screen().availableGeometry()
        cap = QSize(
            min(round(available.width() * 0.98), 1320),
            min(round(available.height() * 0.95), 720),
        )
        self.assertEqual(reader.size(), cap)
        reader.resize(cap.width() + 100, cap.height() + 100)
        self.assertEqual(reader.size(), cap)

        smaller = QSize(cap.width(), cap.height() - 50)
        reader.resize(smaller)
        QApplication.processEvents()
        self.assertEqual(reader.size(), smaller)

        settings = reader.settingsHandler.pack_data(reader)
        from_settings = self.create_widget(OWDabam2DSurfaceFileReader, stored_settings=settings)
        self.show_reader(from_settings)
        self.assertEqual(from_settings.size(), smaller)

        from_workflow = self.create_widget(OWDabam2DSurfaceFileReader)
        self.assertTrue(from_workflow.restoreGeometryAndLayoutState(reader.saveGeometryAndLayoutState()))
        self.show_reader(from_workflow)
        self.assertEqual(from_workflow.size(), smaller)

    def test_restore_cramped_or_maximized_window_to_cap(self):
        source = self.create_widget(OWDabam2DSurfaceFileReader)
        source.layout().setSizeConstraint(QLayout.SetNoConstraint)
        source.setMinimumSize(0, 0)
        source.resize(100, 100)
        self.assertEqual(source.size(), QSize(100, 100))

        for state in (Qt.WindowNoState, Qt.WindowMaximized):
            with self.subTest(state=state):
                source.setWindowState(state)
                restored = self.create_widget(OWDabam2DSurfaceFileReader)
                self.assertTrue(restored.restoreGeometryAndLayoutState(source.saveGeometryAndLayoutState()))
                self.show_reader(restored)
                self.assertEqual(restored.size(), restored.maximumSize())
                self.assertFalse(restored.isMaximized())
