from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
from AnyQt.QtWidgets import QMessageBox
from orangewidget.tests.base import WidgetTest

from dabam2d import io
from dabam2d.metadata import DabamMetadata
from orangecontrib.esrf.dabam2d.widgets.extension.ow_batch_loader import OWDabam2DBatchLoader
from orangecontrib.esrf.dabam2d.widgets.extension.ow_surface_file_reader import OWDabam2DSurfaceFileReader


class ReaderMetadataTests(WidgetTest):
    def setUp(self):
        super().setUp()
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)
        self.surface = dict(x=np.arange(4.), y=np.arange(3.), z=np.arange(12.).reshape(3, 4))
        self.w = self.create_widget(OWDabam2DSurfaceFileReader)
        self.w.output_path = str(self.path / "output.h5")
        self.form = self.w._metadata
        self.fields = self.form.fields

    def load(self, name, record=None):
        path = self.path / name
        io.write_height_profile(path, self.surface, dabam=record)
        self.w.file_path = str(path)
        self.w.load_surface()
        self.assertEqual(self.form.record(), record)

    def check_export(self, expected):
        self.w.save_surface()
        data = self.get_output(self.w.Outputs.surface_data, widget=self.w)
        self.assertEqual(data.dabam, expected)
        self.assertEqual(io.read_height_profile(self.w.output_path)["dabam"], expected)
        ns = {}
        with patch("dabam2d.viz.show"), patch("dabam2d.viz.plot_height_profile"):
            exec(self.w._script.get_code(), ns)
        self.assertEqual(ns["surface"]["dabam"], expected)
        replay = io.read_height_profile(self.w.output_path, center=False)
        self.assertEqual(replay["dabam"], expected)
        for key in ("x", "y", "z"):
            np.testing.assert_array_equal(replay[key], getattr(data, key * 2))

    @patch.object(QMessageBox, "critical", side_effect=AssertionError("Unexpected reader error"))
    def test_prefill_edit_replay_and_reset(self, critical):
        self.load("source.h5", DabamMetadata(OPTIC="lens", RM=0.1, FACILITY="ESRF"))
        self.fields["DATA_ORIGIN"].setCurrentText("hybrid")
        self.fields["RM"].setText("-50e-6")
        self.fields["THICK"].setText("0")
        self.fields["FACILITY"].clear()
        self.fields["USER_REFERENCE"].setText("O'Brien – test")
        self.w.transpose = True
        self.w.axes_scale = 1e-3
        self.w._import_settings_changed()
        self.check_export(DabamMetadata(OPTIC="lens", RM=-50e-6, THICK=0,
                                        USER_REFERENCE="O'Brien – test", DATA_ORIGIN="hybrid"))
        self.form.set_record(None)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            self.check_export(None)
        self.fields["FACILITY"].setText("Test")
        self.load("empty.h5")
        self.assertEqual(self.fields["OPTIC"].currentText(), "unknown")
        saved = self.w.settingsHandler.pack_data(self.w)
        restored = self.create_widget(OWDabam2DSurfaceFileReader, stored_settings=saved)
        self.assertIsNone(restored._metadata.record())

    def test_partial_and_invalid_form(self):
        self.load("source.h5")
        self.fields["SCAN_DATE"].setText("2026-02-31")
        self.fields["RM"].setText("nan")
        with self.assertRaisesRegex(ValueError, "RM, SCAN_DATE"):
            self.form.record()
        self.assertNotIn("write_height_profile", self.w._script.get_code())
        with patch.object(self.w, "_show_error") as show_error:
            self.w.save_surface()
        show_error.assert_called_once()
        self.assertIn("Correct or clear these fields before saving.", str(show_error.call_args.args[0]))
        self.assertFalse(Path(self.w.output_path).exists())

        self.fields["DATA_ORIGIN"].setCurrentText("synthetic")
        with self.assertRaisesRegex(ValueError, "RM"):
            self.form.record()
        self.assertNotIn("write_height_profile", self.w._script.get_code())
        self.fields["SCAN_DATE"].clear()
        self.fields["RM"].clear()
        self.check_export(DabamMetadata(DATA_ORIGIN="synthetic"))

    def test_reader_and_batch_rotation_preserve_missing_heights_on_replay(self):
        self.surface["z"][1, 2] = np.nan
        self.w.rotate = True
        self.w.angle_deg = 30.0
        self.w.output_path = ""
        self.load("source.h5")
        heights = self.w._current_surface()["z"]
        self.assertTrue(np.isnan(heights).any())
        self.assertTrue(np.isfinite(heights).any())

        reader_replay = {}
        with patch("dabam2d.viz.show"), patch("dabam2d.viz.plot_height_profile"):
            exec(self.w._script.get_code(), reader_replay)
        np.testing.assert_array_equal(reader_replay["surface"]["z"], heights)

        loader = self.create_widget(OWDabam2DBatchLoader)
        loader.file_paths = [self.w.file_path]
        loader.rotate = True
        loader.angle_deg = self.w.angle_deg
        loader._refresh_files()
        loader._load.click()
        batch, = self.get_output(loader.Outputs.surface_batch, widget=loader)
        np.testing.assert_array_equal(batch.zz, heights)

        batch_replay = {}
        exec(loader._script.get_code(), batch_replay)
        np.testing.assert_array_equal(batch_replay["profiles"][0]["z"], heights)

    @patch.object(QMessageBox, "critical", side_effect=AssertionError("Unexpected reader error"))
    def test_zero_fill_is_applied_only_on_export(self, critical):
        self.surface["z"][1, 2] = np.nan
        self.w.rotate = True
        self.w.angle_deg = 30.0
        self.load("source.h5")
        preview = self.w._current_surface()["z"].copy()
        self.assertTrue(np.isnan(preview).any())

        self.w.save_surface()
        original = self.get_output(self.w.Outputs.surface_data, widget=self.w)
        np.testing.assert_array_equal(original.zz, preview)

        self.w.output_path = str(self.path / "zero-filled.h5")
        self.w.controls.fill_nan.click()
        self.assertIn("numpy.where", self.w._script.get_code())
        self.w.save_surface()
        exported = self.get_output(self.w.Outputs.surface_data, widget=self.w)
        expected = np.where(np.isnan(preview), 0.0, preview)
        np.testing.assert_array_equal(self.w._current_surface()["z"], preview)
        np.testing.assert_array_equal(exported.zz, expected)
        np.testing.assert_array_equal(io.read_height_profile(self.w.output_path)["z"], expected)

        with patch("dabam2d.viz.show"), patch("dabam2d.viz.plot_height_profile"):
            namespace = {}
            exec(self.w._script.get_code(), namespace)
            np.testing.assert_array_equal(namespace["surface"]["z"], expected)
            np.testing.assert_array_equal(io.read_height_profile(self.w.output_path)["z"], expected)

            namespace = {}
            exec(replace(exported.recipe, output_path=None).python_script(), namespace)
            np.testing.assert_array_equal(namespace["surface"]["z"], expected)
