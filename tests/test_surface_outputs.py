from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
from AnyQt.QtWidgets import QMessageBox
from orangewidget.tests.base import WidgetTest

from dabam2d import io
from oasys2.widget.util.widget_objects import OasysThicknessErrorsData
from orangecontrib.esrf.dabam2d.utils.surface_recipe import Dabam2DSurfaceData, SurfaceRecipe
from orangecontrib.esrf.dabam2d.utils.surface_statistics import format_fractal_fit
from orangecontrib.esrf.dabam2d.widgets.extension.ow_profile_blender import OWDabam2DProfileBlender
from orangecontrib.esrf.dabam2d.widgets.extension.ow_surface_file_reader import OWDabam2DSurfaceFileReader
from orangecontrib.esrf.dabam2d.widgets.extension.ow_surface_filtering import OWDabam2DSurfaceFiltering
from orangecontrib.esrf.dabam2d.widgets.extension.ow_surface_fitting import OWDabam2DSurfaceFitting


class SurfaceOutputTests(WidgetTest):
    @patch("AnyQt.QtWidgets.QMessageBox.critical", side_effect=AssertionError("Widget error"))
    def test_save_and_send(self, critical):
        with TemporaryDirectory() as directory:
            source = Path(directory) / "input.h5"
            x, y = np.arange(41) * 1e-5, np.arange(31) * 1e-5
            z = 1e-9 * np.sin(1e5 * x + 2e4 * y[:, None])
            io.write_height_profile(source, dict(x=x, y=y, z=z))
            reader = self.create_widget(OWDabam2DSurfaceFileReader)
            reader.file_path = str(source)
            reader.load_surface()
            original = self.check_outputs(reader, Path(directory) / "reader.h5")
            for cls, prepare in (
                (OWDabam2DProfileBlender, "preview_blend"),
                (OWDabam2DSurfaceFitting, "fit_surface"),
                (OWDabam2DSurfaceFiltering, "filter_surface"),
            ):
                with self.subTest(widget=cls.name):
                    widget = self.create_widget(cls)
                    self.send_signal(widget.Inputs.surface_data, original, widget=widget)
                    path = Path(directory) / (cls.name + ".h5")
                    widget.output_path = str(path)
                    with patch.object(QMessageBox, "information") as message:
                        widget.save_surface()
                    message.assert_called_once()
                    self.assertFalse(path.exists())
                    self.assertIsNone(self.get_output(widget.Outputs.surface_data, widget=widget))
                    getattr(widget, prepare)()
                    calculation = getattr(widget, "_calculation", None)
                    if calculation is None:
                        calculation, compute = widget, "_blend"
                    else:
                        compute = "start"
                        self.process_events(until=lambda: not calculation.running)
                    if cls is OWDabam2DSurfaceFiltering:
                        expected = format_fractal_fit(dict(x=original.xx, y=original.yy, z=original.zz))
                        self.assertIn("PSD slope", expected)
                        self.assertEqual(widget._spectrum_summary.text(), expected)
                        self.assertNotIn("fit_fractal_surface", widget._script.get_code())
                    with patch.object(calculation, compute, side_effect=AssertionError("Save called the calculation")):
                        self.check_outputs(widget, path)
                    self.send_signal(widget.Inputs.surface_data, None, widget=widget)
                    if cls is OWDabam2DSurfaceFiltering:
                        self.assertEqual(widget._spectrum_summary.text(), "")

    def check_outputs(self, widget, path):
        widget.output_path = str(path)
        widget.save_surface()
        surface = self.get_output(widget.Outputs.surface_data, widget=widget)
        thickness = self.get_output(widget.Outputs.thickness_errors_data, widget=widget)
        self.assertIs(type(surface), Dabam2DSurfaceData)
        self.assertIsInstance(surface.recipe, SurfaceRecipe)
        self.assertIs(type(thickness), OasysThicknessErrorsData)
        self.assertEqual(surface.surface_data_file, str(path))
        self.assertEqual(thickness.thickness_error_profile_data_files, [str(path)])
        saved = io.read_height_profile(path, center=False)
        for key, values in zip("xyz", (surface.xx, surface.yy, surface.zz)):
            np.testing.assert_array_equal(values, saved[key])
        return surface
