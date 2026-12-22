"""Sum height maps from files and connected DABAM2D widgets."""

from pathlib import Path

from AnyQt.QtWidgets import QFileDialog, QLabel, QListWidget, QMessageBox
from orangewidget import gui
from orangewidget.settings import Setting
from orangewidget.widget import Input, MultiInput, Output
from silx.gui.colors import Colormap

from dabam2d import io
from dabam2d.processing import sum_profiles
from oasys2.canvas.util.canvas_util import add_widget_parameters_to_module
from oasys2.widget import gui as oasysgui
from oasys2.widget.util.widget_objects import OasysSurfaceData, OasysThicknessErrorsData
from oasys2.widget.widget import OWWidget
from orangecontrib.esrf.util.python_script import PythonScript

from orangecontrib.esrf.dabam2d.utils.surface_blending import blend_script_problem, blending_script
from orangecontrib.esrf.dabam2d.utils.surface_controls import (
    SurfaceControls,
    add_surface_map_tab,
    draw_surface_map,
    percentile_limits,
    regular_image_axis,
    size_sidebar,
    surface_form,
)
from orangecontrib.esrf.dabam2d.utils.surface_export import choose_output_file, export_tabs, output_file, save_and_send
from orangecontrib.esrf.dabam2d.utils.surface_statistics import format_height_statistics
from orangecontrib.esrf.dabam2d.utils.widget_geometry import Dabam2DWindowGeometry


HDF5_FILES = "HDF5 Files (*.h5 *.hdf5 *.hdf)"


class OWDabam2DProfileBlender(SurfaceControls, Dabam2DWindowGeometry, OWWidget):
    name = "Profile Blender"
    id = "dabam2d_profile_blender"
    description = "Sum registered metrology height maps on a common grid"
    icon = "icons/blender.png"
    priority = 1.2
    keywords = ["dabam2d", "blend", "sum", "metrology", "surface"]

    class Inputs:
        surface_data = MultiInput("Surface Data", OasysSurfaceData, auto_summary=False)
        surface_batch = Input("Surface Batch", list, default=True, auto_summary=False)

    class Outputs:
        surface_data = Output("Surface Data", OasysSurfaceData, default=True, auto_summary=False)
        thickness_errors_data = Output("Thickness Errors Data", OasysThicknessErrorsData, auto_summary=False)

    file_paths = Setting([])
    range_mode = Setting(0)
    output_path = Setting("dabam2d_metrology_sum.h5")

    def __init__(self):
        super().__init__()
        self._batch = []
        self._surfaces = []
        size_sidebar(self)
        self.tabs_control_area, settings, self._editor = export_tabs(self.controlArea)

        input_box = oasysgui.widgetBox(settings, "Input")
        self._sources = QListWidget(input_box)
        self._sources.setMaximumHeight(150)
        self._sources.currentRowChanged.connect(self._source_selected)
        input_box.layout().addWidget(self._sources)
        buttons = oasysgui.widgetBox(input_box, orientation="horizontal")
        gui.button(buttons, self, "Add Files…", callback=self._select_files, autoDefault=False)
        self._remove = gui.button(buttons, self, "Remove File", callback=self._remove_file, autoDefault=False)

        preview = oasysgui.widgetBox(settings, "Preview")
        gui.comboBox(
            preview, self, "range_mode", label="Range", orientation="horizontal",
            items=["Intersection", "Union"], callback=self._invalidate,
        )
        self._preview = gui.button(preview, self, "Preview Blend", callback=self.preview_blend, autoDefault=False)

        output = oasysgui.widgetBox(settings, "Output")
        surface_form(output).addRow("File path", self._path_field("output_path", self._output_changed, self._select_output))
        self._save = gui.button(output, self, "Save and Send", callback=self.save_surface, autoDefault=False)
        self._summary = QLabel(settings)
        self._summary.setWordWrap(True)
        settings.layout().addWidget(self._summary)
        gui.rubber(settings)

        self._tabs = oasysgui.tabWidget(self.mainArea)
        _, self._image = add_surface_map_tab(self._tabs, "Image")
        self._x_slope_tab, self._x_slope = add_surface_map_tab(self._tabs, "X slope (dz/dx)")
        self._y_slope_tab, self._y_slope = add_surface_map_tab(self._tabs, "Y slope (dz/dy)")
        self._script_tab = oasysgui.createTabPage(self._tabs, "Python Script")
        self._script = PythonScript()
        self._editor.changed.connect(self._output_changed)
        self._script_tab.layout().addWidget(self._script)
        self._tabs.currentChanged.connect(self._update_current_tab)
        self._refresh_sources()

    @Inputs.surface_data
    def set_surface(self, index, surface):
        self._surfaces[index] = surface

    @Inputs.surface_data.insert
    def insert_surface(self, index, surface):
        self._surfaces.insert(index, surface)

    @Inputs.surface_data.remove
    def remove_surface(self, index):
        del self._surfaces[index]

    @Inputs.surface_batch
    def set_batch(self, batch):
        self._batch = batch or []

    def handleNewSignals(self):
        self._refresh_sources()

    def _select_files(self):
        start = str(Path(self.file_paths[-1]).parent) if self.file_paths else ""
        paths, _ = QFileDialog.getOpenFileNames(self, "Select DABAM2D Files", start, HDF5_FILES)
        files = list(dict.fromkeys([*self.file_paths, *paths]))
        if files != self.file_paths:
            first_new = len(self.file_paths)
            self.file_paths = files
            self._refresh_sources(first_new)

    def _source_selected(self, row):
        self._remove.setEnabled(0 <= row < len(self.file_paths))

    def _remove_file(self):
        row = self._sources.currentRow()
        if 0 <= row < len(self.file_paths):
            self.file_paths = self.file_paths[:row] + self.file_paths[row + 1:]
            self._refresh_sources(row)

    def _refresh_sources(self, row=0):
        self._sources.clear()
        for path in self.file_paths:
            self._add_source(Path(path).name, path)
        for kind, surfaces in (("Batch", self._batch), ("Connected", self._individual_surfaces())):
            for index, surface in enumerate(surfaces, 1):
                if surface is None:
                    continue
                recipe = getattr(surface, "recipe", None)
                path = getattr(surface, "surface_data_file", None) or getattr(recipe, "source_path", None)
                label = Path(path).name if path else f"Surface {index}"
                self._add_source(f"{label} ({kind})", path)
        count = self._sources.count()
        self._sources.setCurrentRow(min(row, count - 1))
        self._source_selected(self._sources.currentRow())
        self._preview.setEnabled(bool(count))
        self._invalidate()

    def _add_source(self, label, path):
        self._sources.addItem(label)
        if path:
            self._sources.item(self._sources.count() - 1).setToolTip(str(path))

    def _invalidate(self):
        self._preview_surface = None
        self._slopes_ready = False
        self._script_dirty = True
        for plot in (self._image, self._x_slope, self._y_slope):
            plot.clear()
            plot.setGraphTitle("")
        self._update_current_tab()
        count = self._sources.count()
        self._summary.setText(f"{count} surfaces ready to blend" if count else "No surfaces selected")
        self.setStatusMessage("")

    def _individual_surfaces(self):
        if len(self._batch) == 1:
            # Catalog Browser sends the same single surface on both outputs.
            return [surface for surface in self._surfaces if surface is not self._batch[0]]
        return self._surfaces

    def _connected_surfaces(self):
        return (surface for surface in (*self._batch, *self._individual_surfaces()) if surface is not None)

    def _domain(self):
        return ("intersection", "union")[self.range_mode]

    def _update_current_tab(self):
        tab = self._tabs.currentWidget()
        if tab is self._script_tab and self._script_dirty:
            self._update_script()
            self._script_dirty = False
        if (tab in (self._x_slope_tab, self._y_slope_tab)
                and self._preview_surface is not None and not self._slopes_ready):
            self._draw_slopes(self._preview_surface)
            self._slopes_ready = True

    def _output_changed(self):
        self._script_dirty = True
        self._update_current_tab()

    def _update_script(self):
        individual = self._individual_surfaces()
        problem = blend_script_problem(self.file_paths, self._batch, individual)
        if problem is not None:
            self._script.set_code(problem)
            return
        try:
            dabam = self._editor.record()
        except ValueError as error:
            self._script.set_code(f"# DABAM2D metadata — {error}\n")
            return
        self._script.set_code(blending_script(
            self.file_paths, self._batch, individual,
            domain=self._domain(), output=output_file(self.output_path), dabam=dabam,
        ))

    def _blend(self):
        profiles = []
        for path in self.file_paths:
            try:
                profiles.append(io.read_height_profile(Path(path).expanduser(), center=False))
            except OSError as error:
                raise ValueError(f"{path}: {error}") from error
        profiles.extend(
            {"x": surface.xx, "y": surface.yy, "z": surface.zz}
            for surface in self._connected_surfaces()
        )
        return sum_profiles(profiles, domain=self._domain())

    def _show_blend(self, surface):
        x, y, z = (surface[key] for key in ("x", "y", "z"))
        vmin, vmax = percentile_limits(z)
        self._slopes_ready = False
        for plot in (self._image, self._x_slope, self._y_slope):
            plot.clear()
            plot.setGraphTitle("")
        draw_surface_map(
            self._image, x, y, z, "Height [m]",
            colormap=Colormap(name="viridis", vmin=vmin, vmax=vmax),
        )
        pitches = [
            f"Δ{label} = {(axis[-1] - axis[0]) / (axis.size - 1):.6g} m"
            if regular_image_axis(axis) else f"Δ{label}: {'single sample' if axis.size == 1 else 'nonuniform'}"
            for label, axis in (("x", x), ("y", y))
        ]
        self._summary.setText(
            f"{x.size} × {y.size} samples\n{' · '.join(pitches)}\n{format_height_statistics(z)}"
        )

        self._preview_surface = surface
        self._update_current_tab()

    def preview_blend(self):
        try:
            self._show_blend(self._blend())
        except (OSError, TypeError, ValueError) as error:
            self._invalidate()
            self._show_error(error)

    def _select_output(self):
        path = choose_output_file(self, self.output_path, file_filter=HDF5_FILES)
        if path:
            self.output_path = path
            self._output_changed()

    def save_surface(self):
        surface = self._preview_surface
        if surface is None:
            QMessageBox.information(self, "DABAM2D", "Select or connect surfaces and click Preview Blend before saving.")
            return
        try:
            destination = output_file(self.output_path)
            if destination is None:
                self._select_output()
                destination = output_file(self.output_path)
                if destination is None:
                    return

            self.output_path = str(destination)
            self._output_changed()
            save_and_send(self, destination, surface)
        except (OSError, TypeError, ValueError) as error:
            self._show_error(error)


add_widget_parameters_to_module(__name__)
