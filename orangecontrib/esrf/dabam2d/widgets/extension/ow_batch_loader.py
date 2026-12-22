"""Load several metrology surfaces with a shared set of adjustments."""

from pathlib import Path

from AnyQt.QtWidgets import QFileDialog, QLabel, QListWidget
from orangewidget import gui
from orangewidget.settings import Setting
from orangewidget.widget import Output
from silx.gui.colors import Colormap

from dabam2d import io
from oasys2.canvas.util.canvas_util import add_widget_parameters_to_module
from oasys2.widget import gui as oasysgui
from oasys2.widget.util.widget_objects import OasysThicknessErrorsData
from oasys2.widget.widget import OWWidget
from orangecontrib.esrf.util.python_script import PythonScript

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
    batch_destinations,
    confirm_batch_overwrite,
    write_surface_batch,
)
from orangecontrib.esrf.dabam2d.utils.surface_recipe import (
    Dabam2DSurfaceData,
    Operation,
    SurfaceRecipe,
    profile_load_loop,
)
from orangecontrib.esrf.dabam2d.utils.surface_statistics import format_height_statistics
from orangecontrib.esrf.dabam2d.utils.widget_geometry import Dabam2DWindowGeometry


class OWDabam2DBatchLoader(SurfaceControls, Dabam2DWindowGeometry, OWWidget):
    name = "Batch Loader"
    id = "dabam2d_batch_loader"
    description = "Read and apply the same adjustments to several metrology height maps"
    icon = "icons/batch-processing.png"
    priority = 1.1
    keywords = ["dabam2d", "batch", "metrology", "surface"]

    class Outputs:
        surface_batch = Output("Surface Batch", list, default=True, auto_summary=False)
        thickness_errors_data = Output("Thickness Errors Data", OasysThicknessErrorsData, auto_summary=False)

    file_paths = Setting([])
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

    def __init__(self):
        super().__init__()
        self._batch = []
        self._thickness_paths = []
        size_sidebar(self)

        input_box = oasysgui.widgetBox(self.controlArea, "Input")
        self._files = QListWidget(input_box)
        self._files.setMaximumHeight(120)
        self._files.currentRowChanged.connect(self._preview_surface)
        input_box.layout().addWidget(self._files)
        buttons = oasysgui.widgetBox(input_box, orientation="horizontal")
        gui.button(buttons, self, "Add Files…", callback=self._select_files, autoDefault=False)
        self._remove = gui.button(buttons, self, "Remove", callback=self._remove_file, autoDefault=False)
        self._add_import_controls(surface_form(input_box), self._adjustments_changed)

        self._add_adjustment_controls()

        output = oasysgui.widgetBox(self.controlArea, "Output")
        self._load = gui.button(output, self, "Load and Send", callback=self.load_batch, autoDefault=False)
        self._save_thickness = gui.button(output, self, "Save and Send Thickness Errors",
                                          callback=self.save_thickness_errors, autoDefault=False)
        self._summary = QLabel(self.controlArea)
        self._summary.setWordWrap(True)
        self.controlArea.layout().addWidget(self._summary)
        gui.rubber(self.controlArea)

        self._tabs = oasysgui.tabWidget(self.mainArea)
        _, self._image = add_surface_map_tab(self._tabs, "Image")
        self._x_slope_tab, self._x_slope = add_surface_map_tab(self._tabs, "X slope (dz/dx)")
        self._y_slope_tab, self._y_slope = add_surface_map_tab(self._tabs, "Y slope (dz/dy)")
        script_tab = oasysgui.createTabPage(self._tabs, "Python Script")
        self._script = PythonScript()
        script_tab.layout().addWidget(self._script)
        self._tabs.currentChanged.connect(self._update_slope_previews)
        self._refresh_files()

    def _select_files(self):
        start = str(Path(self.file_paths[-1]).parent) if self.file_paths else ""
        paths, _ = QFileDialog.getOpenFileNames(self, "Select Metrology Files", start, METROLOGY_FILES)
        files = list(dict.fromkeys([*self.file_paths, *paths]))
        if files != self.file_paths:
            self.file_paths = files
            self._refresh_files()

    def _remove_file(self):
        row = self._files.currentRow()
        if row >= 0:
            self.file_paths = self.file_paths[:row] + self.file_paths[row + 1:]
            self._refresh_files(row)

    def _refresh_files(self, row=0):
        self._adjustments_changed()
        self._files.clear()
        for path in self.file_paths:
            self._files.addItem(Path(path).name)
            self._files.item(self._files.count() - 1).setToolTip(path)
        self._files.setCurrentRow(min(row, len(self.file_paths) - 1))
        self._load.setEnabled(bool(self.file_paths))

    def _adjustments_changed(self):
        self._radius_edit.setEnabled(self.fill_nans)
        self._rotation_edit.setEnabled(self.rotate)
        if self._batch:
            self._batch = []
            self.Outputs.surface_batch.send(None)
        if self._thickness_paths:
            self._thickness_paths = []
            self.Outputs.thickness_errors_data.send(None)
        self._save_thickness.setEnabled(False)
        self._clear_previews()
        self._update_script()
        count = len(self.file_paths)
        self._summary.setText(f"{count} files selected" if count else "No files selected")
        self.setStatusMessage("")

    def _clear_previews(self):
        self._slopes_ready = False
        for plot in (self._image, self._x_slope, self._y_slope):
            plot.clear()
            plot.setGraphTitle("")

    def _update_script(self):
        paths = [str(Path(path).expanduser().absolute()) for path in self.file_paths]
        operations = tuple(Operation(function.__name__, tuple(args.items())) for function, args in self._operations())
        lines = ["from dabam2d import io, processing", ""]
        lines.extend(profile_load_loop(
            paths, self.axes_scale, self.height_scale, operations,
            center=bool(self.coordinate_origin), initialize=True,
        ))
        if self._thickness_paths:
            lines.extend((
                "", f"thickness_paths = {self._thickness_paths!r}",
                "for path, profile in zip(thickness_paths, profiles):",
                '    io.write_height_profile(path, profile, dabam=profile.get("dabam"), overwrite=True)',
            ))
        lines.append("")
        self._script.set_code("\n".join(lines))

    def load_batch(self):
        self._adjustments_changed()
        operations = tuple(self._operations())
        recipes = tuple(Operation(function.__name__, tuple(args.items())) for function, args in operations)
        center = bool(self.coordinate_origin)
        batch = []
        for filename in self.file_paths:
            path = Path(filename).expanduser().absolute()
            try:
                surface = io.read_height_profile(
                    path, axes_scale=self.axes_scale, height_scale=self.height_scale, center=center,
                )
                for function, args in operations:
                    surface = function(surface, **args)
            except (OSError, ValueError, TypeError) as error:
                self._show_error(ValueError(f"{path.name}: {error}"))
                return
            batch.append(Dabam2DSurfaceData(
                xx=surface["x"], yy=surface["y"], zz=surface["z"], meta=surface.get("meta"),
                recipe=SurfaceRecipe(
                    source_path=str(path), axes_scale=self.axes_scale,
                    height_scale=self.height_scale, operations=recipes, center=center, dabam=surface.get("dabam"),
                ),
            ))
        if batch:
            self._batch = batch
            self._preview_surface(self._files.currentRow())
            self._save_thickness.setEnabled(True)
            self.Outputs.surface_batch.send(batch)
            self.setStatusMessage(f"Sent {len(batch)} surfaces")

    def save_thickness_errors(self):
        if not self._batch:
            return
        start = getattr(self, "working_directory", "") or str(Path.cwd())
        folder = QFileDialog.getExistingDirectory(self, "Save Thickness Error Profiles", start)
        if not folder:
            return
        sources = [Path(surface.recipe.source_path) for surface in self._batch]
        try:
            paths = batch_destinations(folder, [f"{source.stem}.h5" for source in sources], sources=sources)
            replace = confirm_batch_overwrite(self, paths)
            if replace is None:
                return
            profiles = [{"x": surface.xx, "y": surface.yy, "z": surface.zz, "dabam": surface.dabam}
                        for surface in self._batch]
            write_surface_batch(profiles, paths, replace=replace)
        except (OSError, ValueError, TypeError) as error:
            self._show_error(error)
            return
        self._thickness_paths = [str(path) for path in paths]
        self.Outputs.thickness_errors_data.send(OasysThicknessErrorsData(
            thickness_error_profile_data_files=list(self._thickness_paths),
        ))
        self._update_script()
        self.setStatusMessage(f"Saved and sent {len(paths)} thickness profiles")

    def _preview_surface(self, row):
        self._remove.setEnabled(row >= 0)
        if not 0 <= row < len(self._batch):
            return
        surface = self._batch[row]
        self._clear_previews()
        vmin, vmax = percentile_limits(surface.zz)
        draw_surface_map(
            self._image, surface.xx, surface.yy, surface.zz, "Height [m]",
            colormap=Colormap(name="viridis", vmin=vmin, vmax=vmax),
        )
        self._summary.setText(
            f"{surface.xx.size} × {surface.yy.size} samples\n{format_height_statistics(surface.zz)}"
        )
        self._update_slope_previews()

    def _update_slope_previews(self):
        row = self._files.currentRow()
        if (self._slopes_ready or not 0 <= row < len(self._batch)
                or self._tabs.currentWidget() not in (self._x_slope_tab, self._y_slope_tab)):
            return
        surface = self._batch[row]
        self._draw_slopes({"x": surface.xx, "y": surface.yy, "z": surface.zz})
        self._slopes_ready = True


add_widget_parameters_to_module(__name__)
