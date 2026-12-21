"""Load, preview, and save a single DABAM2D surface."""

from pathlib import Path

import numpy
from AnyQt.QtWidgets import QLabel, QMessageBox
from orangewidget import gui
from orangewidget.settings import Setting
from orangewidget.widget import Output
from silx.gui.colors import Colormap

from dabam2d import io
from oasys2.canvas.util.canvas_util import add_widget_parameters_to_module
from oasys2.widget import gui as oasysgui
from oasys2.widget.util.widget_objects import OasysSurfaceData, OasysThicknessErrorsData
from oasys2.widget.widget import OWWidget
from orangecontrib.shadow4.util.python_script import PythonScript

from orangecontrib.esrf.dabam2d.utils.surface_controls import (
    METROLOGY_FILES,
    SurfaceControls,
    add_surface_map_tab,
    draw_surface_map,
    percentile_limits,
    size_sidebar,
    surface_form,
)
from orangecontrib.esrf.dabam2d.utils.surface_export import (
    choose_output_file, export_tabs, output_file, save_and_send, suggest_output_file,
)
from orangecontrib.esrf.dabam2d.utils.surface_recipe import Operation, SurfaceRecipe
from orangecontrib.esrf.dabam2d.utils.surface_statistics import format_height_statistics
from orangecontrib.esrf.dabam2d.utils.widget_geometry import Dabam2DWindowGeometry


class OWDabam2DSurfaceFileReader(SurfaceControls, Dabam2DWindowGeometry, OWWidget):
    name = "Surface File Reader"
    id = "dabam2d_surface_file_reader"
    description = "Read and adjust a single metrology height map"
    icon = "icons/raw.png"
    priority = 1
    keywords = ["dabam2d", "metrology", "height", "surface"]

    class Outputs:
        surface_data = Output("Surface Data", OasysSurfaceData, default=True, auto_summary=False)
        thickness_errors_data = Output("Thickness Errors Data", OasysThicknessErrorsData, auto_summary=False)

    file_path = Setting("")
    height_scale = Setting(1.0)
    axes_scale = Setting(1.0)
    coordinate_origin = Setting(0)
    fill_nans = Setting(False)
    fill_radius = Setting(2)
    subtract_minimum = Setting(False)
    transpose = Setting(False)
    flip_x = Setting(False)
    flip_y = Setting(False)
    rotate = Setting(False)
    angle_deg = Setting(0.0)
    output_path = Setting("dabam2d_metrology.h5")
    fill_nan = Setting(False)

    def __init__(self):
        super().__init__()
        self._loaded_surface = None
        self._adjusted_surface = None
        self._slopes_ready = False

        size_sidebar(self)

        self.tabs_control_area, settings, self._metadata = export_tabs(self.controlArea)

        input_box = oasysgui.widgetBox(settings, "Input")
        input_form = surface_form(input_box)
        input_form.addRow("File path", self._path_field("file_path", self._input_changed, self._select_input))
        self._add_import_controls(input_form, self._import_settings_changed)
        gui.button(input_box, self, "Load", callback=self.load_surface, autoDefault=False)

        self._add_adjustment_controls(settings)

        preview = oasysgui.widgetBox(settings, "Preview")
        self._render_button = gui.button(preview, self, "Preview Surface", callback=self.render_surface, autoDefault=False)

        output = oasysgui.widgetBox(settings, "Output")
        surface_form(output).addRow(
            "File path", self._path_field("output_path", self._update_script, self._select_output)
        )
        gui.checkBox(output, self, "fill_nan", "Replace NaNs with zero on export", callback=self._update_script)
        self._save_button = gui.button(output, self, "Save and Send", callback=self.save_surface, autoDefault=False)

        self._summary = QLabel("No surface loaded", settings)
        self._summary.setWordWrap(True)
        settings.layout().addWidget(self._summary)
        gui.rubber(settings)

        self._tabs = oasysgui.tabWidget(self.mainArea)
        self._image_tab, self._image = add_surface_map_tab(self._tabs, "Image")
        self._x_slope_tab, self._x_slope = add_surface_map_tab(self._tabs, "X slope (dz/dx)")
        self._y_slope_tab, self._y_slope = add_surface_map_tab(self._tabs, "Y slope (dz/dy)")

        script_tab = oasysgui.createTabPage(self._tabs, "Python Script")
        self._script = PythonScript()
        script_tab.layout().addWidget(self._script)
        self._metadata.changed.connect(self._update_script)
        self._tabs.currentChanged.connect(self._update_slope_previews)
        self._input_changed()

    def _select_input(self):
        path = oasysgui.selectFileFromDialog(
            self, self.file_path, "Select Metrology File",
            file_extension_filter=METROLOGY_FILES,
        )
        if path != self.file_path:
            self.file_path = path
            self._input_changed()

    def _input_changed(self):
        self._loaded_surface = None
        self._metadata.set_record(None)
        self._metadata.setEnabled(False)
        self._adjustments_changed()

    def _import_settings_changed(self):
        if self._loaded_surface is None:
            self._update_script()
        else:
            self._load_surface(keep_edits=True)

    def _adjustments_changed(self):
        self._adjusted_surface = None
        self._slopes_ready = False
        self._radius_edit.setEnabled(self.fill_nans)
        self._rotation_edit.setEnabled(self.rotate)
        self._update_script()
        for plot in (self._image, self._x_slope, self._y_slope):
            plot.clear()
            plot.setGraphTitle("")
        if self._loaded_surface is None:
            self._summary.setText("No surface loaded")
            self._render_button.setEnabled(False)
            return

        try:
            surface = self._current_surface()
            height = surface["z"]
            vmin, vmax = percentile_limits(height)
            draw_surface_map(
                self._image, surface["x"], surface["y"], height, "Height [m]",
                colormap=Colormap(name="viridis", vmin=vmin, vmax=vmax),
            )
        except Exception as error:
            self._adjusted_surface = None
            self._summary.setText("Preview unavailable")
            self._render_button.setEnabled(False)
            self._show_error(error)
        else:
            self._render_button.setEnabled(True)
            self._update_slope_previews()

    def _update_script(self):
        if self._loaded_surface is None:
            self._script.set_code("# Load a metrology file to generate the script.\n")
            return

        output = output_file(self.output_path)
        try:
            recipe = self._recipe(str(output) if output is not None else None)
        except ValueError as error:
            self._script.set_code(f"# DABAM2D metadata — {error}\n")
            return
        self._script.set_code(recipe.python_script())

    def _recipe(self, output_path):
        recipe = SurfaceRecipe(
            source_path=str(Path(self.file_path).expanduser().absolute()),
            axes_scale=self.axes_scale,
            height_scale=self.height_scale,
            center=bool(self.coordinate_origin),
            operations=tuple(
                Operation(operation.__name__, tuple(arguments.items()))
                for operation, arguments in self._operations()
            ),
            output_path=output_path,
            dabam=self._metadata.record(),
        )
        if output_path is not None and self.fill_nan:
            recipe = recipe.append(Operation("replace_nans_with_zero", ()))
        return recipe

    def load_surface(self):
        self._tabs.setCurrentWidget(self._image_tab)
        self._load_surface()

    def _load_surface(self, *, keep_edits=False):
        if not keep_edits:
            self._input_changed()
        try:
            if not self.file_path.strip():
                raise ValueError("Select a metrology file first.")
            self._loaded_surface = io.read_height_profile(
                Path(self.file_path).expanduser(),
                axes_scale=self.axes_scale,
                height_scale=self.height_scale,
                center=bool(self.coordinate_origin),
            )
        except Exception as error:
            self._input_changed()
            self._show_error(error)
        else:
            if not keep_edits:
                self._metadata.set_record(self._loaded_surface["dabam"])
            self._metadata.setEnabled(True)
            self._adjustments_changed()

    def _current_surface(self):
        if self._loaded_surface is None:
            raise ValueError("Load a surface first.")
        if self._adjusted_surface is None:
            surface = self._loaded_surface
            for operation, arguments in self._operations():
                surface = operation(surface, **arguments)
            self._adjusted_surface = surface

            z = surface["z"]
            ny, nx = z.shape
            self._summary.setText(
                f"{nx} × {ny} samples · {numpy.isnan(z).sum()} NaNs\n{format_height_statistics(z)}"
            )
        return self._adjusted_surface

    def _update_slope_previews(self):
        if (self._slopes_ready or self._adjusted_surface is None
                or self._tabs.currentWidget() not in (self._x_slope_tab, self._y_slope_tab)):
            return
        self._draw_slopes(self._adjusted_surface)
        self._slopes_ready = True

    def _select_output(self):
        source = Path(self.file_path).expanduser() if self.file_path.strip() else None
        start = suggest_output_file(self.output_path, source, "dabam2d")
        path = choose_output_file(self, start)
        if path:
            self.output_path = str(output_file(path))
            self._update_script()

    def save_surface(self):
        surface = self._adjusted_surface
        if surface is None:
            QMessageBox.information(self, "DABAM2D", "Click Load before saving.")
            return
        try:
            destination = output_file(self.output_path)
            if destination is None:
                self._select_output()
                destination = output_file(self.output_path)
                if destination is None:
                    return

            self.output_path = str(destination)
            recipe = self._recipe(self.output_path)
            self._script.set_code(recipe.python_script())
            save_and_send(self, destination, surface, recipe=recipe, fill_nan=self.fill_nan)
        except Exception as error:
            self._show_error(error)


add_widget_parameters_to_module(__name__)
