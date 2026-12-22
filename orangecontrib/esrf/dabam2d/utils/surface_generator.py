"""Common controls, preview and export for synthetic DABAM2D maps."""

import numpy as np
from AnyQt.QtWidgets import QLabel, QMessageBox
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from orangewidget import gui
from orangewidget.settings import Setting
from orangewidget.widget import Output
from silx.gui.colors import Colormap

from oasys2.widget import gui as oasysgui
from oasys2.widget.gui import Styles
from oasys2.widget.util.widget_objects import OasysSurfaceData, OasysThicknessErrorsData
from oasys2.widget.widget import OWWidget
from orangecontrib.esrf.util.python_script import PythonScript

from orangecontrib.esrf.dabam2d.utils.surface_controls import (
    SurfaceControls,
    add_surface_map_tab,
    draw_surface_map,
    percentile_limits,
    size_sidebar,
    surface_form,
)
from orangecontrib.esrf.dabam2d.utils.surface_export import choose_output_file, export_tabs, output_file, save_and_send
from orangecontrib.esrf.dabam2d.utils.surface_recipe import metadata_script, surface_write_line
from orangecontrib.esrf.dabam2d.utils.surface_statistics import format_height_statistics
from orangecontrib.esrf.dabam2d.utils.widget_geometry import Dabam2DWindowGeometry


class SurfaceGenerator(SurfaceControls, Dabam2DWindowGeometry, OWWidget, openclass=True):
    class Outputs:
        surface_data = Output("Surface Data", OasysSurfaceData, default=True, auto_summary=False)
        thickness_errors_data = Output("Thickness Errors Data", OasysThicknessErrorsData, auto_summary=False)

    size_x_mm = Setting(10.0)
    size_y_mm = Setting(10.0)
    pixel_um = Setting(10.0)
    seed = Setting(42)

    def __init__(self):
        super().__init__()
        self._surface = None
        size_sidebar(self)
        self.tabs_control_area, settings, self._editor = export_tabs(self.controlArea)
        row = oasysgui.widgetBox(settings, "", addSpace=False, orientation="horizontal")
        self._generate_button = gui.button(row, self, "Generate", callback=self.generate)
        self._generate_button.setStyleSheet(Styles.button_blue)

        grid = oasysgui.widgetBox(settings, "Surface Grid")
        self._number(grid, "size_x_mm", "Horizontal size [mm]", float, self._changed)
        self._number(grid, "size_y_mm", "Vertical size [mm]", float, self._changed)
        self._number(grid, "pixel_um", "Pixel size [µm]", float, self._changed)
        self._grid_label = QLabel()
        grid.layout().addWidget(self._grid_label)
        self._add_parameters(oasysgui.widgetBox(settings, self.name))

        preview = oasysgui.widgetBox(settings, "Preview")
        self._preview_button = gui.button(preview, self, "Preview Surface", callback=self.render_surface,
                                          autoDefault=False)
        self._summary = QLabel()
        self._summary.setWordWrap(True)
        output = oasysgui.widgetBox(settings, "Output")
        surface_form(output).addRow("File path", self._path_field("output_path", self._update_script, self._select_output))
        self._save_button = gui.button(output, self, "Save and Send", callback=self.save_surface, autoDefault=False)
        settings.layout().addWidget(self._summary)
        gui.rubber(settings)

        self._tabs = oasysgui.tabWidget(self.mainArea)
        _, self._image = add_surface_map_tab(self._tabs, "Image")
        _, self._x_slope = add_surface_map_tab(self._tabs, "X Slope")
        _, self._y_slope = add_surface_map_tab(self._tabs, "Y Slope")
        detail = oasysgui.createTabPage(self._tabs, self.detail_title)
        self._figure = Figure(layout="constrained")
        self._canvas = FigureCanvasQTAgg(self._figure)
        detail.layout().addWidget(self._canvas)
        self._detail_summary = QLabel()
        self._detail_summary.setWordWrap(True)
        detail.layout().addWidget(self._detail_summary)
        script = oasysgui.createTabPage(self._tabs, "Python Script")
        self._script = PythonScript()
        self._editor.changed.connect(self._update_script)
        script.layout().addWidget(self._script)
        self._changed()

    def _grid(self):
        sx, sy, pitch = self.size_x_mm / 1000, self.size_y_mm / 1000, self.pixel_um / 1e6
        if not np.isfinite([sx, sy, pitch]).all() or pitch <= 0 or min(sx, sy) < pitch:
            raise ValueError("Use a positive pixel size and at least one pixel interval per axis.")
        return sx, sy, pitch, round(sx / pitch) + 1, round(sy / pitch) + 1

    def _changed(self):
        try:
            *_, nx, ny = self._grid()
            self._grid_label.setText(f"Grid (X × Y)    {nx} × {ny} pixels")
        except (ValueError, OverflowError):
            self._grid_label.setText("Invalid grid")
        self.setStatusMessage("")
        self._surface = None
        self._preview_button.setEnabled(False)
        self._summary.setText("Click Generate to preview the surface.")
        for plot in (self._image, self._x_slope, self._y_slope):
            plot.clear()
            plot.setGraphTitle("")
        self._figure.clear()
        self._detail_summary.clear()
        self._detail_summary.hide()
        self._canvas.draw_idle()
        self._update_script()

    def generate(self):
        self._changed()
        try:
            surface, lines = self._generate(*self._grid())
            z = surface["z"]
            vmin, vmax = percentile_limits(z)
            draw_surface_map(self._image, surface["x"], surface["y"], z, "Height [m]",
                           colormap=Colormap(name="viridis", vmin=vmin, vmax=vmax))
            self._draw_slopes(surface)
            detail_summary = self._draw_detail(surface)
            self._detail_summary.setText(detail_summary or "")
            self._detail_summary.setVisible(bool(detail_summary))
            self._canvas.draw_idle()
            self._summary.setText(format_height_statistics(z))
            self._surface = surface
            self._lines = lines
            self._update_script()
            self._preview_button.setEnabled(True)
        except Exception as error:
            self._changed()
            self._show_error(error)

    def _current_surface(self):
        if self._surface is None:
            raise ValueError("Generate a surface first.")
        return self._surface

    def _update_script(self):
        if self._surface is None:
            self._script.set_code("# Click Generate to create a reproducible script.")
            return
        try:
            dabam = self._editor.record()
        except ValueError as error:
            self._script.set_code(f"# DABAM2D metadata — {error}\n")
            return
        lines = list(self._lines)
        if dabam is not None:
            lines.insert(lines.index(""), "from dabam2d.metadata import DabamMetadata")
        lines.extend(metadata_script(dabam))
        path = output_file(self.output_path.strip())
        if path:
            lines.extend(["", surface_write_line(path)])
        lines.extend(["", "viz.plot_height_profile(surface, aspect_ratio=False)", self.detail_script, "viz.show()"])
        self._script.set_code("\n".join(lines) + "\n")

    def _select_output(self):
        path = choose_output_file(self, self.output_path)
        if path:
            self.output_path = str(output_file(path.strip()))
            self._update_script()

    def save_surface(self):
        if self._surface is None:
            QMessageBox.information(self, "DABAM2D", "Click Generate before saving.")
            return
        try:
            destination = output_file(self.output_path.strip())
            if destination is None:
                self._select_output()
                destination = output_file(self.output_path.strip())
            if destination is None:
                return
            if not save_and_send(self, destination, self._surface):
                return
            self._update_script()
        except Exception as error:
            self._show_error(error)
