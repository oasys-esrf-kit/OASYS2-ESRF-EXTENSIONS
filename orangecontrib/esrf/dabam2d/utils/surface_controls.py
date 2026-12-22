"""Shared sidebar controls and map presentation for DABAM2D widgets."""

import numpy
from AnyQt.QtCore import Qt, QTimer
from AnyQt.QtGui import QFontDatabase, QFontMetrics
from AnyQt.QtWidgets import QDialog, QDialogButtonBox, QFormLayout, QMessageBox, QScrollArea, QSplitter, QVBoxLayout
from matplotlib.figure import Figure
from orangewidget import gui
from silx.gui.colors import Colormap
from silx.gui.plot import Plot2D

from dabam2d import processing
from oasys2.widget import gui as oasysgui
from oasys2.widget.gui import FigureCanvas3D


DEFAULT_SIDEBAR_WIDTH = 370
METROLOGY_FILES = (
    "Metrology Files (*.h5 *.hdf5 *.hdf *.dat *.datx *.xyz *.txt "
    "*.opd *.opdx *.OPD *.OPDX);;All Files (*)"
)


class _SurfaceMap(Plot2D):
    """Fit each new map after the tab has its visible plot dimensions."""

    def __init__(self):
        super().__init__()
        self._fit_pending = False
        self.setKeepDataAspectRatio(True)
        self.getMaskAction().setVisible(False)
        self.getRoiAction().setVisible(False)
        self.getColorBarWidget().setVisible(True)

    def fit_map(self):
        self._fit_pending = True
        if self.isVisible():
            QTimer.singleShot(0, self._fit_if_visible)

    def showEvent(self, event):
        super().showEvent(event)
        if self._fit_pending:
            QTimer.singleShot(0, self._fit_if_visible)

    def _fit_if_visible(self):
        if self._fit_pending and self.isVisible():
            self._fit_pending = False
            self.resetZoom()


def size_sidebar(widget):
    widget.controlArea.setMinimumWidth(widget.CONTROL_AREA_WIDTH - 40)
    # Reserve space on the sidebar container too. Otherwise Qt can
    # clip the controls inside the scroll area when resizing the splitter.
    sidebar = widget.controlArea
    while sidebar.parentWidget() is not None and sidebar.parentWidget() is not widget:
        if isinstance(sidebar, QScrollArea) or isinstance(sidebar.parentWidget(), QSplitter):
            sidebar.setMinimumWidth(widget.CONTROL_AREA_WIDTH)
            break
        sidebar = sidebar.parentWidget()


def add_surface_map_tab(tabs, label):
    tab = oasysgui.createTabPage(tabs, label)
    plot = _SurfaceMap()
    tab.layout().addWidget(plot)
    return tab, plot


def surface_form(parent):
    form = QFormLayout()
    form.setLabelAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    form.setFieldGrowthPolicy(QFormLayout.ExpandingFieldsGrow)
    parent.layout().addLayout(form)
    return form


def fixed_width_font():
    font = QFontDatabase.systemFont(QFontDatabase.FixedFont)
    metrics = QFontMetrics(font)
    if metrics.horizontalAdvance("i") != metrics.horizontalAdvance("W"):
        font.setFamilies(["Menlo", "DejaVu Sans Mono", "Consolas", "Courier New"])
    return font


def draw_surface_map(plot, x, y, values, title, *, colormap=None):
    # A silx image has a constant pitch on each axis. Keep the native
    # scatter view for surfaces with nonuniform or singleton axes.
    if regular_image_axis(x) and regular_image_axis(y):
        dx = (x[-1] - x[0]) / (x.size - 1)
        dy = (y[-1] - y[0]) / (y.size - 1)
        plot.addImage(
            values, origin=(x[0] - dx / 2, y[0] - dy / 2), scale=(dx, dy),
            legend=title.split(" [", 1)[0], colormap=colormap,
        )
    else:
        xx, yy = numpy.meshgrid(x, y, copy=False)
        plot.addScatter(xx.ravel(), yy.ravel(), values.ravel(), legend=title.split(" [", 1)[0], colormap=colormap)
    plot.setGraphXLabel("X [m]")
    plot.setGraphYLabel("Y [m]")
    plot.setGraphTitle(title)
    plot.fit_map()


def draw_height_map(plot, surface, label):
    values = surface["z"] * 1e9
    vmin, vmax = percentile_limits(values)
    plot.clear()
    draw_surface_map(
        plot, surface["x"] * 1e3, surface["y"] * 1e3, values, f"{label} [nm]",
        colormap=Colormap(name="viridis", vmin=vmin, vmax=vmax),
    )
    plot.setGraphXLabel("X [mm]")
    plot.setGraphYLabel("Y [mm]")


def percentile_limits(*maps):
    samples = numpy.concatenate([values[numpy.isfinite(values)] for values in maps])
    if not samples.size:
        return None, None
    lower, upper = numpy.percentile(samples, (1, 99))
    return lower, upper


def regular_image_axis(axis):
    return axis.size > 1 and numpy.allclose(
        numpy.diff(axis), (axis[-1] - axis[0]) / (axis.size - 1), rtol=1e-4, atol=0,
    )


class SurfaceControls:
    """Shared sidebar controls and map presentation for surface widgets."""

    CONTROL_AREA_WIDTH = DEFAULT_SIDEBAR_WIDTH
    NUMBER_WIDTH = 90

    def _add_import_controls(self, form, callback):
        origin = gui.comboBox(
            None, self, "coordinate_origin",
            items=["Preserve file coordinates", "Center X and Y"], callback=callback,
        )
        origin.setToolTip("Centering subtracts the mean of each coordinate axis.")
        form.addRow("Coordinate origin", origin)
        for setting, label in (("height_scale", "Height scaling"), ("axes_scale", "Coordinate scaling")):
            field = oasysgui.widgetBox(None, orientation="horizontal")
            self._number(field, setting, None, float, callback)
            gui.rubber(field)
            form.addRow(label, field)

    def _add_adjustment_controls(self, parent=None):
        adjustments = oasysgui.widgetBox(self.controlArea if parent is None else parent, "Basic Adjustments")
        fill_row = oasysgui.widgetBox(adjustments, orientation="horizontal")
        gui.checkBox(fill_row, self, "fill_nans", "Fill NaNs (radius in pixel)", callback=self._adjustments_changed)
        gui.rubber(fill_row)
        self._radius_edit = self._number(
            fill_row, "fill_radius", None, int, self._adjustments_changed,
        )
        for setting, label in (
            ("subtract_minimum", "Subtract minimum height"),
            ("transpose", "Transpose"),
            ("flip_x", "Flip X"),
            ("flip_y", "Flip Y"),
        ):
            gui.checkBox(adjustments, self, setting, label, callback=self._adjustments_changed)
        rotation_row = oasysgui.widgetBox(adjustments, orientation="horizontal")
        gui.checkBox(rotation_row, self, "rotate", "Rotation (degrees)", callback=self._adjustments_changed)
        gui.rubber(rotation_row)
        self._rotation_edit = self._number(
            rotation_row, "angle_deg", None, float, self._adjustments_changed,
        )

    def _number(self, parent, setting, label, value_type, callback):
        return oasysgui.lineEdit(
            parent, self, setting, label, valueType=value_type,
            orientation="horizontal", callback=callback, controlWidth=self.NUMBER_WIDTH,
        )

    def _path_field(self, setting, callback, browse):
        row = oasysgui.widgetBox(None, orientation="horizontal")
        oasysgui.lineEdit(row, self, setting, callback=callback)
        gui.button(row, self, "…", callback=browse, width=30, autoDefault=False)
        return row

    def _operations(self):
        """Return the enabled library calls in widget order."""
        if self.fill_nans:
            yield processing.fill_missing_heights, {"radius": self.fill_radius}
        if self.subtract_minimum:
            yield processing.subtract_minimum_height, {}
        if self.transpose:
            yield processing.transpose_surface, {}
        if self.flip_x:
            yield processing.flip_surface, {"axis": "x"}
        if self.flip_y:
            yield processing.flip_surface, {"axis": "y"}
        if self.rotate:
            yield processing.rotate_surface, {"angle_deg": self.angle_deg}

    def _draw_slopes(self, surface):
        try:
            surface = processing.surface_gradients(surface)
        except ValueError as error:
            for plot in (self._x_slope, self._y_slope):
                plot.setGraphTitle(str(error))
            return

        x_slope, y_slope = (surface[key] * 1e6 for key in ("dzdx", "dzdy"))
        vmin, vmax = percentile_limits(x_slope, y_slope)
        for plot, values, title in (
            (self._x_slope, x_slope, "X slope [µrad]"),
            (self._y_slope, y_slope, "Y slope [µrad]"),
        ):
            colormap = Colormap(name="RdBu_r", vmin=vmin, vmax=vmax)
            draw_surface_map(plot, surface["x"], surface["y"], values, title, colormap=colormap)

    def render_surface(self):
        try:
            surface = self._current_surface()
            x, y, z = (surface[key] for key in ("x", "y", "z"))
            dialog = QDialog(self)
            dialog.setAttribute(Qt.WA_DeleteOnClose)
            dialog.setWindowTitle("Surface Preview")
            dialog.resize(740, 580)
            layout = QVBoxLayout(dialog)
            figure = Figure(figsize=(7, 5), layout="constrained")
            axis = figure.add_subplot(projection="3d")
            canvas = FigureCanvas3D(fig=figure, ax=axis, show_legend=False, show_buttons=False)
            xx, yy = numpy.meshgrid(x, y, copy=False)
            vmin, vmax = percentile_limits(z)
            colors = {"cmap": "viridis", "vmin": vmin, "vmax": vmax}
            if min(z.shape) > 1:
                axis.plot_surface(xx, yy, z, **colors, rcount=100, ccount=100)
            else:
                axis.scatter(xx.ravel(), yy.ravel(), z.ravel(), c=z.ravel(), **colors)
            axis.set(xlabel="X [m]", ylabel="Y [m]", zlabel="Height [m]")
            layout.addWidget(canvas)
            buttons = QDialogButtonBox(QDialogButtonBox.Close, parent=dialog)
            buttons.rejected.connect(dialog.close)
            layout.addWidget(buttons)
            dialog.show()
        except Exception as error:
            self._show_error(error)

    def _show_error(self, error):
        QMessageBox.critical(self, "DABAM2D", str(error))
        if self.IS_DEVELOP:
            raise error
