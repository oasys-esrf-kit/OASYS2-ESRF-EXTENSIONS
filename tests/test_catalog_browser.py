from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
from AnyQt.QtCore import QItemSelectionModel, Qt
from AnyQt.QtTest import QTest
from AnyQt.QtWidgets import QMessageBox
from orangecanvas.registry import WidgetDescription
from orangecanvas.scheme import Scheme
from orangewidget.tests.base import WidgetTest

from dabam2d import io, viz
from dabam2d.catalog import build_catalog
from dabam2d.metadata import DabamMetadata
from oasys2.widget.util.widget_objects import OasysThicknessErrorsData
from orangecontrib.esrf.dabam2d.utils.surface_recipe import Dabam2DSurfaceData
from orangecontrib.esrf.dabam2d.widgets.extension.ow_catalog_browser import OFFICIAL_CATALOG, OWDabam2DCatalogBrowser
from orangecontrib.esrf.dabam2d.widgets.extension.ow_profile_blender import OWDabam2DProfileBlender
from orangecontrib.esrf.dabam2d.widgets.extension.ow_slice import OWDabam2DSlice


class BrowserTests(WidgetTest):
    def setUp(self):
        super().setUp()
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        for optic, pitch, origin in (("mirror", 0.01, "synthetic"), ("lens", 0.001, None)):
            x, y = np.arange(6) * pitch, np.arange(4) * pitch
            z = y[:, None] + x
            z[0, 0] = np.nan
            io.write_height_profile(self.folder / f"{optic}.h5", dict(x=x, y=y, z=z),
                                    dabam=DabamMetadata(OPTIC=optic, RM=-0.1, FACILITY="A & B",
                                                        DATA_ORIGIN=origin))
        build_catalog(self.folder)
        self.source = str(self.folder / "dabam2d-summary.json")
        self.output = self.folder / "output"
        self.output.mkdir()
        self.widget = self.create_widget(OWDabam2DCatalogBrowser, stored_settings={
            "local": True, "catalog_path": self.source, "output_folder": str(self.output),
        })
        self.errors = []
        self.widget._show_error = self.errors.append

    def wait(self, *, errors=False):
        for _ in range(250):
            QTest.qWait(10)
            if self.widget._watcher is None:
                break
        self.assertIsNone(self.widget._watcher)
        if not errors:
            self.assertFalse(self.errors, self.errors)

    def test_select_retrieve_replay_and_send_single(self):
        w = self.widget
        w.show()
        self.assertEqual(w._table.rowCount(), 0)
        w._database_button.click()
        self.wait()
        self.assertEqual(w._table.rowCount(), 2)
        w._table.sortItems(6, Qt.DescendingOrder)
        w._table.selectRow(0)
        self.assertTrue(w._metadata.isReadOnly())
        self.assertFalse(hasattr(w, "_editor"))
        self.assertIn("A & B", w._metadata.toPlainText())
        self.assertFalse(w._loaded)
        self.assertFalse(w._save.isEnabled())
        w._retrieve.click()
        self.wait()
        _, profile = w._loaded[0]
        self.assertEqual(w._tabs.currentWidget(), w._image_tab)
        self.assertEqual(w._image.getActiveImage().getColormap().getName(), "viridis")
        for plot in (w._x_slope, w._y_slope):
            self.assertEqual(plot.getActiveImage().getColormap().getName(), "RdBu_r")
        w._save.click()
        surface = self.get_output(w.Outputs.surface_data)
        thickness = self.get_output(w.Outputs.thickness_errors_data)
        self.assertIs(type(surface), Dabam2DSurfaceData)
        self.assertEqual(surface.dabam, profile["dabam"])
        self.assertEqual(surface.surface_data_file, str(self.output / "mirror.h5"))
        batch = self.get_output(w.Outputs.surface_batch)
        self.assertEqual(len(batch), 1)
        self.assertIs(batch[0], surface)
        blender = self.create_widget(OWDabam2DProfileBlender)
        self.send_signal(blender.Inputs.surface_batch, batch, widget=blender)
        self.assertEqual(blender._sources.count(), 1)
        self.send_signal(blender.Inputs.surface_data, surface, widget=blender)
        self.assertEqual(blender._sources.count(), 1)
        np.testing.assert_array_equal(blender._blend()["z"], surface.zz)
        blender._update_script()
        self.assertEqual(blender._script.get_code().count(repr(surface.surface_data_file)), 1)
        self.assertIs(type(thickness), OasysThicknessErrorsData)
        self.assertEqual(thickness.thickness_error_profile_data_files, [surface.surface_data_file])
        slicer = self.create_widget(OWDabam2DSlice)
        self.send_signal(slicer.Inputs.surface_data, surface, widget=slicer)
        np.testing.assert_array_equal(slicer._surface["z"], surface.zz)
        self.send_signal(slicer.Inputs.surface_data, None, widget=slicer)
        self.assertIsNone(slicer._surface)
        saved = io.read_height_profile(self.output / "mirror.h5", center=False)
        self.assertEqual(saved["dabam"], profile["dabam"])
        replay_folder = self.folder / "replay"
        replay_folder.mkdir()
        w.output_path = str(replay_folder / "mirror.h5")
        w._update_script()
        with patch.object(viz, "plot_height_profile"), patch.object(viz, "show"):
            namespace = {}
            exec(w._script.get_code(), namespace)
        replay = io.read_height_profile(replay_folder / "mirror.h5", center=False)
        self.assertEqual(replay["dabam"], saved["dabam"])
        for key, array in zip("xyz", (surface.xx, surface.yy, surface.zz)):
            np.testing.assert_array_equal(saved[key], array)
            np.testing.assert_array_equal(replay[key], array)
            np.testing.assert_array_equal(namespace["profile"][key], array)
        w._table.selectRow(1)
        self.assertEqual(w._loaded[0][0]["id"], "mirror.h5")
        self.assertIs(self.get_output(w.Outputs.surface_data), surface)
        w._retrieve.click()
        self.wait()
        self.assertEqual(w._loaded[0][0]["id"], "lens.h5")
        w.output_path = str(self.folder / "lens.h5")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.No):
            w._save.click()
        self.assertIs(self.get_output(w.Outputs.surface_data), surface)
        self.assertEqual(io.read_height_profile(self.folder / "lens.h5")["dabam"].OPTIC, "lens")

    def test_replace_nan_only_on_export(self):
        w = self.widget
        w.retrieve_database()
        self.wait()
        w._table.selectRow(0)
        w.retrieve_selected()
        self.wait()
        self.assertFalse(w.fill_nan)
        w.controls.fill_nan.click()
        w._save.click()
        _, profile = w._loaded[0]
        expected = np.nan_to_num(profile["z"])
        self.assertTrue(np.isnan(profile["z"][0, 0]))
        np.testing.assert_array_equal(self.get_output(w.Outputs.surface_data).zz, expected)
        saved = io.read_height_profile(self.output / "lens.h5", center=False)
        np.testing.assert_array_equal(saved["z"], expected)
        self.assertEqual(saved["dabam"], profile["dabam"])
        replay_folder = self.folder / "replay"
        replay_folder.mkdir()
        w.output_path = str(replay_folder / "lens.h5")
        w._update_script()
        with patch.object(viz, "plot_height_profile"), patch.object(viz, "show"):
            exec(w._script.get_code(), {})
        np.testing.assert_array_equal(io.read_height_profile(replay_folder / "lens.h5")["z"], expected)

    def test_batch_selection_preview_overwrite_and_signals(self):
        source_profile = self.folder / "mirror.h5"
        (self.folder / "unselected.h5").write_bytes(source_profile.read_bytes())
        build_catalog(self.folder)
        w = self.widget
        w.retrieve_database()
        self.wait()
        w._table.sortItems(0, Qt.DescendingOrder)
        self.assertEqual(w._table.rowCount(), 3)
        w._table.selectRow(1)
        w.retrieve_selected()
        self.wait()
        w._save.click()
        single = self.get_output(w.Outputs.surface_data)
        single_batch = self.get_output(w.Outputs.surface_batch)
        self.assertEqual(single.surface_data_file, str(self.output / "mirror.h5"))

        model = w._table.selectionModel()
        model.select(w._table.model().index(2, 0), QItemSelectionModel.Select | QItemSelectionModel.Rows)
        w.retrieve_selected()
        self.wait()
        self.assertEqual([entry["id"] for entry, _ in w._loaded], ["mirror.h5", "lens.h5"])
        self.assertIs(self.get_output(w.Outputs.surface_data), single)
        self.assertIs(self.get_output(w.Outputs.surface_batch), single_batch)
        w._profiles.setCurrentIndex(1)
        self.assertIn("Profile: lens.h5", w._metadata.toPlainText())
        self.assertIn("lens.h5", w._summary.text())
        check, optic = w._fields["optic"]
        check.setChecked(True)
        optic.setCurrentText("lens")
        w.apply_filters()
        self.assertEqual(w._table.rowCount(), 1)
        self.assertEqual(w._profiles.count(), 2)

        lens_path = self.output / "lens.h5"
        lens_path.write_bytes(b"existing file")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.No) as question:
            w._save.click()
        question.assert_called_once()
        self.assertEqual(lens_path.read_bytes(), b"existing file")
        self.assertIs(self.get_output(w.Outputs.surface_data), single)
        self.assertIs(self.get_output(w.Outputs.surface_batch), single_batch)
        thickness = self.get_output(w.Outputs.thickness_errors_data)
        self.assertEqual(thickness.thickness_error_profile_data_files, [single.surface_data_file])

        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes) as question:
            w._save.click()
        question.assert_called_once()
        self.assertIn("mirror.h5", question.call_args.args[2])
        self.assertIn("lens.h5", question.call_args.args[2])
        self.assertEqual(set(self.output.iterdir()), {self.output / "mirror.h5", lens_path})
        self.assertIsNone(self.get_output(w.Outputs.surface_data))
        batch = self.get_output(w.Outputs.surface_batch)
        expected_paths = [str(self.output / "mirror.h5"), str(lens_path)]
        self.assertEqual([data.surface_data_file for data in batch], expected_paths)
        thickness = self.get_output(w.Outputs.thickness_errors_data)
        self.assertIsInstance(thickness, OasysThicknessErrorsData)
        self.assertEqual(thickness.thickness_error_profile_data_files, expected_paths)
        for data in batch:
            self.assertIsInstance(data, Dabam2DSurfaceData)
            saved = io.read_height_profile(data.surface_data_file, center=False)
            self.assertEqual(data.dabam, saved["dabam"])
            np.testing.assert_array_equal(data.zz, saved["z"])

        blender = self.create_widget(OWDabam2DProfileBlender)
        self.send_signal(blender.Inputs.surface_batch, batch, widget=blender)
        blender._update_script()
        for data in batch:
            self.assertIn(repr(data.surface_data_file), blender._script.get_code())

        replay_folder = self.folder / "replay"
        replay_folder.mkdir()
        w.output_folder = str(replay_folder)
        w._update_script()
        namespace = {}
        exec(w._script.get_code(), namespace)
        self.assertEqual(namespace["selected_ids"], ["mirror.h5", "lens.h5"])
        self.assertEqual({path.name for path in replay_folder.iterdir()}, {"mirror.h5", "lens.h5"})

        w._table.selectRow(0)
        w.retrieve_selected()
        self.wait()
        w.output_path = str(lens_path)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            w._save.click()
        single = self.get_output(w.Outputs.surface_data)
        self.assertEqual(single.surface_data_file, str(lens_path))
        batch = self.get_output(w.Outputs.surface_batch)
        self.assertEqual(len(batch), 1)
        self.assertIs(batch[0], single)

    def test_canvas_prefers_the_batch_link_to_profile_blender(self):
        scheme = Scheme()
        browser = scheme.new_node(WidgetDescription(**OWDabam2DCatalogBrowser.get_widget_description()))
        blender = scheme.new_node(WidgetDescription(**OWDabam2DProfileBlender.get_widget_description()))
        slicer = scheme.new_node(WidgetDescription(**OWDabam2DSlice.get_widget_description()))

        batch, surface = scheme.propose_links(browser, blender)
        self.assertEqual((batch[0].name, batch[1].name), ("Surface Batch", "Surface Batch"))
        self.assertGreater(batch[2], surface[2])
        self.assertEqual(scheme.propose_links(browser, slicer)[0][0].name, "Surface Data")

    def test_output_defaults_follow_oasys_working_directory(self):
        names = ["lens.h5", "mirror.h5", "repeat-1.h5", "repeat-2.h5", "repeat-3.h5"]
        for name in names[2:]:
            (self.folder / name).write_bytes((self.folder / "mirror.h5").read_bytes())
        build_catalog(self.folder)
        w = self.widget
        w.output_folder = "."
        w.setWorkingDirectory(str(self.output))
        self.assertEqual(w.controls.folder_path.text(), str(self.output))
        w.show()
        w.retrieve_database()
        self.wait()
        w._table.selectRow(0)
        self.assertEqual(w._output_label.text(), "File path")
        self.assertEqual(w.controls.output_path.text(), str(self.output / "lens.h5"))
        w._table.selectAll()
        self.assertEqual(w._output_label.text(), "Folder")
        self.assertEqual(w.controls.folder_path.text(), str(self.output))
        w.retrieve_selected()
        self.wait()
        w._save.click()
        self.assertEqual([data.surface_data_file for data in self.get_output(w.Outputs.surface_batch)],
                         [str(self.output / name) for name in names])
        self.assertIsNone(self.get_output(w.Outputs.surface_data))
        combo_edge = w._profiles.mapTo(w.controlArea, w._profiles.rect().topRight()).x()
        retrieve_edge = w._retrieve.mapTo(w.controlArea, w._retrieve.rect().topRight()).x()
        self.assertEqual(combo_edge, retrieve_edge)

    def test_failed_batch_export_does_not_send_partial_batch(self):
        w = self.widget
        w.retrieve_database()
        self.wait()
        w._table.selectAll()
        w.retrieve_selected()
        self.wait()
        lens_path = self.output / "lens.h5"
        lens_path.write_bytes(b"existing file")
        write = io.write_height_profile

        def fail_second_write(path, *args, **kwargs):
            if path.name == "mirror.h5":
                raise OSError("disk full")
            return write(path, *args, **kwargs)

        with (patch.object(io, "write_height_profile", side_effect=fail_second_write),
              patch.object(QMessageBox, "question", return_value=QMessageBox.Yes)):
            w._save.click()
        self.assertIn("Could not save mirror.h5: disk full", str(self.errors.pop()))
        self.assertEqual(lens_path.read_bytes(), b"existing file")
        self.assertEqual(set(self.output.iterdir()), {lens_path})
        self.assertIsNone(self.get_output(w.Outputs.surface_batch))
        self.assertIsNone(self.get_output(w.Outputs.surface_data))
        self.assertIsNone(self.get_output(w.Outputs.thickness_errors_data))

    def test_bounds_and_reset(self):
        w = self.widget
        w.retrieve_database()
        self.wait()
        check, optic = w._fields["optic"]
        check.setChecked(True)
        optic.setCurrentText("lens")
        check, low, high = w._fields["rm"]
        check.setChecked(True)
        w.apply_filters()
        self.assertIsInstance(self.errors.pop(), ValueError)
        high.setText("-1e-1")
        w.apply_filters()
        self.assertEqual(w._table.rowCount(), 1)
        self.assertIn("rm=(None, -0.1)", w._script.get_code())
        low.setText("0")
        w.apply_filters()
        self.assertIsInstance(self.errors.pop(), ValueError)
        w.reset_filters()
        self.assertEqual(w._table.rowCount(), 2)
        self.assertFalse(w._retrieve.isEnabled())

    def test_data_type_column_and_filter(self):
        w = self.widget
        w.retrieve_database()
        self.wait()
        column = w._table.columnCount() - 1
        self.assertEqual(w._table.horizontalHeaderItem(column - 1).text(), "Facility")
        self.assertEqual(w._table.horizontalHeaderItem(column).text(), "Data type")
        self.assertEqual(w._table.item(0, column).text(), "—")
        self.assertEqual(w._table.item(1, column).text(), "synthetic")

        check, menu = w._fields["data_origin"]
        grid = w._filter_box.layout().itemAt(0).layout()
        height_rms, *_ = w._fields["height_rms"]
        height_row = grid.getItemPosition(grid.indexOf(height_rms))[0]
        self.assertIs(grid.itemAtPosition(height_row + 1, 0).widget(), check)
        self.assertFalse(menu.isEnabled())
        self.assertEqual([menu.itemText(index) for index in range(menu.count())],
                         ["experimental", "hybrid", "synthetic"])
        check.click()
        menu.setCurrentText("synthetic")
        w.apply_filters()
        self.assertEqual(w._table.rowCount(), 1)
        self.assertEqual(w._table.item(0, column).text(), "synthetic")
        namespace = {}
        exec(w._script.get_code(), namespace)
        self.assertEqual([entry["id"] for entry in namespace["matches"]], ["mirror.h5"])

        w.reset_filters()
        self.assertEqual(w._table.rowCount(), 2)
        self.assertFalse(menu.isEnabled())

    @patch("orangecontrib.esrf.dabam2d.widgets.extension.ow_catalog_browser.load_catalog")
    def test_explicit_retrieval_only(self, load):
        w = self.widget
        w.catalog_path = "https://example.org/catalog.json"
        w.retrieve_database()
        self.assertIsInstance(self.errors.pop(), ValueError)
        w._official.click()
        load.assert_not_called()
        load.return_value = {"profiles": []}
        w.retrieve_database()
        self.wait()
        load.assert_called_once_with(OFFICIAL_CATALOG)

    def test_reopen_and_mismatched_profile(self):
        w = self.widget
        settings = w.settingsHandler.pack_data(w)
        restored = self.create_widget(OWDabam2DCatalogBrowser, stored_settings=settings)
        self.assertEqual(restored.output_folder, str(self.output))
        self.assertTrue(restored._local.isChecked())
        self.assertEqual(restored.catalog_path, self.source)
        self.assertIsNone(restored._watcher)
        self.assertFalse(restored._loaded)
        w.retrieve_database()
        self.wait()
        w._table.selectRow(1)
        w.retrieve_selected()
        self.wait()
        loaded = w._loaded
        w._table.selectAll()
        item = w._table.item(1, 0)
        entry = item.data(Qt.UserRole)
        entry["WIDTH"] = 1.
        item.setData(Qt.UserRole, entry)
        w.retrieve_selected()
        self.wait(errors=True)
        self.assertIn("mirror.h5: Profile width", str(self.errors.pop()))
        self.assertIs(w._loaded, loaded)
        self.assertEqual(w._profiles.currentText(), "mirror.h5")

    def test_migrates_old_output_path_to_folder(self):
        w = self.create_widget(OWDabam2DCatalogBrowser, stored_settings={
            "__version__": 2, "output_path": str(self.output / "old-name.h5"),
        })
        self.assertEqual(w.output_folder, str(self.output))

    def test_lens_and_mirror_use_file_reader_labels(self):
        w = self.widget
        w.retrieve_database()
        self.wait()
        for row in range(2):
            w._table.selectRow(row)
            w.retrieve_selected()
            self.wait()
            self.assertEqual(w._image.getGraphTitle(), "Height [m]")
            for axis, plot in (("X", w._x_slope), ("Y", w._y_slope)):
                label = f"{axis} slope [µrad]"
                self.assertEqual(plot.getGraphTitle(), label)
                self.assertIn(label, w._metadata.toPlainText())

    @patch("orangecontrib.esrf.dabam2d.widgets.extension.ow_catalog_browser.load_catalog")
    def test_build_date_tracks_loaded_catalog(self, load):
        w = self.widget
        self.assertEqual(w._build_date.text(), "")
        load.return_value = {"profiles": [], "statistics": {"build_date": "2026-12-16T12:19:32+00:00"}}
        w.retrieve_database()
        self.wait()
        w.reset_filters()
        self.assertEqual(w._build_date.text(), "Database built 2026-12-16 12:19:32 UTC")
        w._official.click()
        self.assertEqual(w._build_date.text(), "")
        for stats in (None, {"build_date": "invalid"}):
            load.return_value = {"profiles": [], "statistics": stats}
            w.retrieve_database()
            self.wait()
            self.assertEqual(w._build_date.text(), "Database build date unavailable")
