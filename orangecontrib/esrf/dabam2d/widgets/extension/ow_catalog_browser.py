"""Browse an official or local DABAM2D catalog and export selected profiles."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path

import numpy as np
from AnyQt.QtCore import QSignalBlocker, Qt
from AnyQt.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QFileDialog, QGridLayout, QHBoxLayout, QLabel,
    QLineEdit, QMessageBox, QRadioButton, QStackedWidget, QTableWidget, QTableWidgetItem, QPlainTextEdit,
)
from orangewidget import gui
from orangewidget.settings import Setting
from orangewidget.utils.concurrent import FutureWatcher
from orangewidget.widget import Output
from silx.gui.colors import Colormap

from dabam2d import metadata
from dabam2d.catalog import filter_catalog, load_catalog
from oasys2.canvas.util.canvas_util import add_widget_parameters_to_module
from oasys2.widget import gui as oasysgui
from oasys2.widget.util.widget_objects import OasysSurfaceData, OasysThicknessErrorsData
from oasys2.widget.widget import OWWidget
from orangecontrib.esrf.util.python_script import PythonScript

from orangecontrib.esrf.dabam2d.utils.catalog_browser import (
    build_date_label,
    catalog_destinations,
    catalog_row_values,
    catalog_script,
    metadata_text,
    retrieve_profiles,
    save_catalog_profiles,
    validate_entries,
)
from orangecontrib.esrf.dabam2d.utils.surface_controls import (
    SurfaceControls,
    add_surface_map_tab,
    draw_surface_map,
    fixed_width_font,
    percentile_limits,
    size_sidebar,
    surface_form,
)
from orangecontrib.esrf.dabam2d.utils.surface_export import choose_output_file
from orangecontrib.esrf.dabam2d.utils.surface_statistics import format_height_statistics
from orangecontrib.esrf.dabam2d.utils.widget_geometry import Dabam2DWindowGeometry


OFFICIAL_CATALOG = (
    "https://huggingface.co/datasets/oasys-esrf-kit/dabam2d/resolve/main/catalog/"
    "dabam2d-summary.json"
)


class OWDabam2DCatalogBrowser(SurfaceControls, Dabam2DWindowGeometry, OWWidget):
    name = "Catalog Browser"
    id = "dabam2d_catalog_browser"
    description = "Search DABAM2D and retrieve selected published metrology profiles"
    icon = "icons/server-storage.png"
    priority = 0.9
    keywords = ["dabam2d", "catalog", "database", "metrology"]
    settings_version = 3

    class Outputs:
        surface_data = Output("Surface Data", OasysSurfaceData, default=True, auto_summary=False)
        thickness_errors_data = Output("Thickness Errors Data", OasysThicknessErrorsData, auto_summary=False)
        surface_batch = Output("Surface Batch", list, default=True, auto_summary=False)

    local = Setting(False)
    catalog_path = Setting("")
    output_folder = Setting("")
    fill_nan = Setting(False)

    @classmethod
    def migrate_settings(cls, settings, version):
        super().migrate_settings(settings, version)
        previous_path = settings.pop("output_path", "")
        settings.pop("automatic_name", None)
        if previous_path and not settings.get("output_folder"):
            directory = Path(previous_path).parent
            if directory != Path("."):
                settings["output_folder"] = str(directory)

    def __init__(self):
        super().__init__()
        self._executor = ThreadPoolExecutor(max_workers=1)
        self._watcher = None
        self._catalog = self._source = None
        self._loaded = []
        self._filters = {}
        self.output_path = ""
        self.folder_path = ""
        self._suggested_path = None
        size_sidebar(self)
        self._database = oasysgui.widgetBox(self.controlArea, "Database")
        modes = oasysgui.widgetBox(self._database, orientation="horizontal")
        self._official = QRadioButton("Official DABAM2D")
        self._local = QRadioButton("Local catalog")
        for button in (self._official, self._local):
            modes.layout().addWidget(button)
        self._local.setChecked(self.local)
        self._official.setChecked(not self.local)
        self._local.toggled.connect(self._change_mode)
        self._local_field = self._path_field("catalog_path", self._source_changed, self._browse)
        self._database.layout().addWidget(self._local_field)
        self._database_button = gui.button(self._database, self, "Retrieve Database",
                                           callback=self.retrieve_database, autoDefault=False)
        self._build_filters()
        self._retrieve = gui.button(self.controlArea, self, "Retrieve Selected",
                                    callback=self.retrieve_selected, autoDefault=False)
        self._profiles = QComboBox()
        self._profiles.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self._profiles.currentIndexChanged.connect(self._preview_loaded)
        previews = QHBoxLayout()
        previews.addWidget(QLabel("Loaded profile"))
        previews.addWidget(self._profiles, 1)
        self.controlArea.layout().addLayout(previews)
        output = oasysgui.widgetBox(self.controlArea, "Output")
        self._output_label = QLabel("Folder")
        self._output_fields = QStackedWidget()
        self._output_fields.addWidget(self._path_field("folder_path", self._folder_edited, self._choose_output_folder))
        self._output_fields.addWidget(self._path_field("output_path", self._update_script, self._choose_output_file))
        surface_form(output).addRow(
            self._output_label, self._output_fields,
        )
        gui.checkBox(output, self, "fill_nan", "Replace NaNs with zero on export", callback=self._update_script)
        self._save = gui.button(output, self, "Save and Send", callback=self.save_profiles, autoDefault=False)
        self._build_date = QLabel()
        self._build_date.setWordWrap(True)
        self.controlArea.layout().addWidget(self._build_date)
        gui.rubber(self.controlArea)

        self._tabs = oasysgui.tabWidget(self.mainArea)
        catalog_tab = oasysgui.createTabPage(self._tabs, "Catalog")
        headers = [
            "ID", "Optic", "Shape", "Substrate", "RM [m]", "RS [m]",
            "Width [mm]", "Length [mm]", "RMS [nm]", "Facility", "Data type",
        ]
        self._table = QTableWidget(0, len(headers))
        self._table.setHorizontalHeaderLabels(headers)
        self._table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self._table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._table.verticalHeader().hide()
        self._table.horizontalHeader().setSortIndicator(0, Qt.AscendingOrder)
        self._table.itemSelectionChanged.connect(self._selection_changed)
        catalog_tab.layout().addWidget(self._table)
        self._count = QLabel()
        catalog_tab.layout().addWidget(self._count)
        self._metadata = QPlainTextEdit()
        self._metadata.setReadOnly(True)
        self._metadata.setLineWrapMode(QPlainTextEdit.NoWrap)
        self._metadata.setFont(fixed_width_font())
        oasysgui.createTabPage(self._tabs, "Metadata").layout().addWidget(self._metadata)
        self._image_tab, self._image = add_surface_map_tab(self._tabs, "Image")
        self._x_slope_tab, self._x_slope = add_surface_map_tab(self._tabs, "X slope (dz/dx)")
        self._y_slope_tab, self._y_slope = add_surface_map_tab(self._tabs, "Y slope (dz/dy)")
        self._script = PythonScript()
        oasysgui.createTabPage(self._tabs, "Python Script").layout().addWidget(self._script)
        self._summary = QLabel()
        self._summary.setTextFormat(Qt.PlainText)
        self.mainArea.layout().addWidget(self._summary)
        self._source_changed()

    def _build_filters(self):
        self._filter_box = oasysgui.widgetBox(self.controlArea, "Filters")
        grid = QGridLayout()
        grid.setVerticalSpacing(3)
        self._filter_box.layout().addLayout(grid)
        self._fields = {}
        for row, (key, label, options) in enumerate((
            ("optic", "Optic", metadata.OPTICS),
            ("surface_shape", "Surface shape", metadata.SURFACE_SHAPES),
            ("substrate", "Substrate", ("Al", "Be", "C*", "Si", "Ge", "SiC", "SU-8")),
        )):
            self._add_choice_filter(grid, row, key, label, options)
        for column, title in enumerate(("Min [m]", "Max [m]"), 1):
            grid.addWidget(QLabel(title), 3, column)
        for row, (key, label) in enumerate((("rm", "RM"), ("rs", "RS"), ("width", "Width"),
                                            ("length", "Length"), ("height_rms", "Height RMS")), 4):
            check = QCheckBox(label)
            grid.addWidget(check, row, 0)
            bounds = (QLineEdit(), QLineEdit())
            for column, field in enumerate(bounds, 1):
                field.setEnabled(False)
                field.setToolTip("Metres, e.g. 1e-6. Leave one end blank for an open range.")
                check.toggled.connect(field.setEnabled)
                grid.addWidget(field, row, column)
            self._fields[key] = (check, *bounds)
        self._add_choice_filter(grid, grid.rowCount(), "data_origin", "Data type", sorted(metadata.DATA_ORIGINS))
        actions = oasysgui.widgetBox(self._filter_box, orientation="horizontal")
        gui.button(actions, self, "Reset Filters", callback=self.reset_filters, autoDefault=False)
        gui.button(actions, self, "Apply Filters", callback=self.apply_filters, autoDefault=False)

    def _add_choice_filter(self, grid, row, key, label, options):
        check = QCheckBox(label)
        menu = QComboBox()
        menu.addItems(options)
        menu.setEnabled(False)
        check.toggled.connect(menu.setEnabled)
        grid.addWidget(check, row, 0)
        grid.addWidget(menu, row, 1, 1, 2)
        self._fields[key] = (check, menu)

    def _change_mode(self, local):
        self.local = local
        self._source_changed()

    def _browse(self):
        path, _ = QFileDialog.getOpenFileName(self, "Open Local Catalog", self.catalog_path, "Catalog (*.json)")
        if path:
            self.catalog_path = path
            self._source_changed()

    def _source_changed(self):
        self._local_field.setEnabled(self.local)
        self._source = self._catalog = None
        self._build_date.clear()
        self._filter_box.setEnabled(False)
        self._set_loaded([])
        self._show_entries([])
        self._count.setText("Retrieve a database to browse profiles.")

    def retrieve_database(self):
        self._source_changed()
        source = OFFICIAL_CATALOG
        if self.local:
            source = Path(self.catalog_path.strip()).expanduser().absolute()
            if source.suffix.lower() != ".json" or not source.is_file():
                self._show_error(ValueError("Select an existing local JSON file."))
                return
        self._source = source
        self._start(load_catalog, (source,), self._catalog_loaded, "Retrieving database…")

    def retrieve_selected(self):
        entries = self._selected_entries()
        if entries:
            count = len(entries)
            self._start(retrieve_profiles, (self._source, entries), self._profiles_loaded,
                        f"Retrieving {count} {'profile' if count == 1 else 'profiles'}…")

    def _start(self, function, args, on_success, message):
        self._database.setEnabled(False)
        self._filter_box.setEnabled(False)
        self._table.setEnabled(False)
        self._retrieve.setEnabled(False)
        self._save.setEnabled(False)
        self.setStatusMessage(message)
        self._watcher = FutureWatcher(parent=self)
        self._watcher.done.connect(partial(self._finished, on_success))
        self._watcher.setFuture(self._executor.submit(function, *args))

    def _finished(self, on_success, future):
        self._watcher.deleteLater()
        self._watcher = None
        self._database.setEnabled(True)
        self._table.setEnabled(True)
        self.setStatusMessage("")
        try:
            on_success(future.result())
        except Exception as error:
            if self._catalog is None:
                self._source_changed()
            self._show_error(error)
        finally:
            self._filter_box.setEnabled(self._catalog is not None)
            self._retrieve.setEnabled(bool(self._selected_entries()))
            self._save.setEnabled(bool(self._loaded))

    def _catalog_loaded(self, catalog):
        validate_entries(catalog["profiles"])
        self._catalog = catalog
        self._build_date.setText(build_date_label(catalog))
        self.reset_filters()

    def _profiles_loaded(self, loaded):
        self._set_loaded(loaded)
        self._tabs.setCurrentWidget(self._image_tab)
        self.setStatusMessage(f"Loaded {len(loaded)} {'profile' if len(loaded) == 1 else 'profiles'}")

    def onDeleteWidget(self):
        if self._watcher is not None:
            self._watcher.done.disconnect()
        self._executor.shutdown(wait=False, cancel_futures=True)
        super().onDeleteWidget()

    def reset_filters(self):
        for check, *fields in self._fields.values():
            check.setChecked(False)
            for field in fields:
                if isinstance(field, QLineEdit):
                    field.clear()
                else:
                    field.setCurrentIndex(0)
        self.apply_filters()

    def apply_filters(self):
        filters = {}
        try:
            for key, (check, *fields) in self._fields.items():
                if not check.isChecked():
                    continue
                if len(fields) == 1:
                    filters[key] = fields[0].currentText()
                else:
                    bounds = tuple(float(f.text()) if f.text().strip() else None for f in fields)
                    if bounds == (None, None):
                        raise ValueError(f"Enter a minimum or maximum for {check.text()}.")
                    filters[key] = bounds
            matches = filter_catalog(self._catalog, **filters)
        except ValueError as error:
            self._show_error(error)
            return
        self._filters = filters
        self._show_entries(matches)
        self._update_script()

    def _show_entries(self, entries):
        self._table.setSortingEnabled(False)
        self._table.clearSelection()
        self._table.setRowCount(0)
        self._table.setRowCount(len(entries))
        for row, entry in enumerate(entries):
            for column, value in enumerate(catalog_row_values(entry)):
                item = QTableWidgetItem()
                item.setData(Qt.DisplayRole, "—" if value is None else value)
                if column == 0:
                    item.setData(Qt.UserRole, entry)
                self._table.setItem(row, column, item)
        self._table.setSortingEnabled(True)
        self._table.resizeColumnsToContents()
        self._tabs.setCurrentIndex(0)
        if self._catalog is not None:
            self._count.setText(f"{len(entries)} of {len(self._catalog['profiles'])} profiles")

    def _selected_entries(self):
        rows = sorted(self._table.selectionModel().selectedRows(), key=lambda index: index.row())
        return [row.data(Qt.UserRole) for row in rows]

    def _selection_changed(self):
        entries = self._selected_entries()
        self._retrieve.setEnabled(bool(entries) and self._watcher is None)
        if not self._loaded:
            self._refresh_output_fields(entries)
            if len(entries) == 1:
                self._metadata.setPlainText(metadata_text(entries[0]))
            elif entries:
                self._metadata.setPlainText(f"{len(entries)} profiles selected. Click Retrieve Selected.")
            else:
                self._metadata.setPlainText("Select a catalog entry.")

    def _set_loaded(self, loaded):
        self._loaded = loaded
        with QSignalBlocker(self._profiles):
            self._profiles.clear()
            self._profiles.addItems([str(entry["id"]) for entry, _ in loaded])
        self._profiles.setEnabled(len(loaded) > 1)
        self._save.setEnabled(bool(loaded) and self._watcher is None)
        if loaded:
            self._preview_loaded(0)
            self._refresh_output_fields([entry for entry, _ in loaded])
        else:
            self._summary.clear()
            for plot in (self._image, self._x_slope, self._y_slope):
                plot.clear()
                plot.setGraphTitle("")
            self._selection_changed()
        self._update_script()

    def _preview_loaded(self, index):
        if index < 0:
            return
        entry, profile = self._loaded[index]
        self._metadata.setPlainText(metadata_text(entry))
        z = profile["z"]
        low, high = percentile_limits(z)
        draw_surface_map(self._image, profile["x"], profile["y"], z, "Height [m]",
                       colormap=Colormap(name="viridis", vmin=low, vmax=high))
        for plot in (self._x_slope, self._y_slope):
            plot.clear()
        self._draw_slopes(profile)
        self._summary.setText(f"{entry['id']}  ·  {z.shape[1]} × {z.shape[0]} samples  ·  "
                              f"{np.isnan(z).sum()} NaNs  ·  {format_height_statistics(z)}")

    def after_change_working_directory(self):
        super().after_change_working_directory()
        entries = [entry for entry, _ in self._loaded] if self._loaded else self._selected_entries()
        self._refresh_output_fields(entries)
        self._update_script()

    def _resolve_output(self, path):
        workdir = Path(getattr(self, "working_directory", "") or Path.cwd())
        return (workdir / Path(path).expanduser()).absolute()

    def _refresh_output_fields(self, entries):
        single = len(entries) == 1
        self.folder_path = str(self._resolve_output(self.output_folder.strip()))
        suggestion = str(Path(self.folder_path) / entries[0]["path"]) if single else None
        if suggestion != self._suggested_path:
            self.output_path = suggestion or ""
            self._suggested_path = suggestion
        self._output_label.setText("File path" if single else "Folder")
        self._output_fields.setCurrentIndex(1 if single else 0)

    def _folder_edited(self):
        self.output_folder = self.folder_path.strip()
        self.folder_path = str(self._resolve_output(self.output_folder))
        self._update_script()

    def _choose_output_folder(self):
        path = QFileDialog.getExistingDirectory(self, "Save Catalog Profiles", self.folder_path)
        if path:
            self.folder_path = path
            self._folder_edited()

    def _choose_output_file(self):
        path = choose_output_file(
            self, self.output_path, title="Save Catalog Profile", file_filter="HDF5 (*.h5 *.hdf5 *.hdf)",
        )
        if path:
            self.output_path = path
            self._update_script()

    def _update_script(self):
        if self._catalog is None:
            self._script.set_code("# Retrieve a database to start a search.\n")
            return
        entries = [entry for entry, _ in self._loaded]
        if len(entries) == 1:
            path = self.output_path.strip()
            output = self._resolve_output(path) if path else None
        else:
            output = self._resolve_output(self.output_folder.strip())
        self._script.set_code(catalog_script(
            self._source, self._filters, entries, output, self.fill_nan,
        ))

    def save_profiles(self):
        if not self._loaded:
            return
        if len(self._loaded) == 1 and not self.output_path.strip():
            self._choose_output_file()
            if not self.output_path.strip():
                return
        entries, profiles = zip(*self._loaded)
        try:
            if len(entries) == 1:
                path = self._resolve_output(self.output_path.strip())
                paths = catalog_destinations(path.parent, [path.name])
            else:
                paths = catalog_destinations(self._resolve_output(self.output_folder.strip()),
                                             [entry["path"] for entry in entries])
            existing = [path for path in paths if path.exists() or path.is_symlink()]
            if existing and not self._confirm_overwrite(existing):
                return
            batch = save_catalog_profiles(profiles, paths, replace=set(existing), fill_nan=self.fill_nan)
        except (OSError, ValueError, TypeError) as error:
            self._show_error(error)
            return
        self._update_script()
        if len(batch) == 1:
            surface, = batch
            self.Outputs.surface_batch.send(None)
            self.Outputs.surface_data.send(surface)
            self.Outputs.thickness_errors_data.send(
                OasysThicknessErrorsData(thickness_error_profile_data_files=[surface.surface_data_file]),
            )
            self.setStatusMessage("Saved and sent")
        else:
            self.Outputs.surface_data.send(None)
            self.Outputs.thickness_errors_data.send(None)
            self.Outputs.surface_batch.send(batch)
            self.setStatusMessage(f"Saved and sent {len(batch)} profiles")

    def _confirm_overwrite(self, paths):
        if len(paths) == 1:
            title = "Replace file?"
            prompt = f"Replace {paths[0]}?"
        else:
            title = "Replace files?"
            names = "\n".join(path.name for path in paths)
            prompt = f"Replace these files in {paths[0].parent}?\n\n{names}"
        return QMessageBox.question(
            self, title, prompt, QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) == QMessageBox.Yes


add_widget_parameters_to_module(__name__)
