"""Filter an OASYS surface and send one frequency component."""

import numpy
from AnyQt.QtCore import Qt
from AnyQt.QtWidgets import QLabel, QMessageBox, QPlainTextEdit
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from orangewidget import gui
from orangewidget.settings import Setting
from orangewidget.widget import Input, Output

from dabam2d import viz
from oasys2.canvas.util.canvas_util import add_widget_parameters_to_module
from oasys2.widget import gui as oasysgui
from oasys2.widget.gui import Styles
from oasys2.widget.util.widget_objects import OasysSurfaceData, OasysThicknessErrorsData
from oasys2.widget.widget import OWWidget
from orangecontrib.esrf.util.python_script import PythonScript

from orangecontrib.esrf.dabam2d.utils.surface_calculation import SurfaceCalculation
from orangecontrib.esrf.dabam2d.utils.surface_analysis import SurfaceAnalysisInput
from orangecontrib.esrf.dabam2d.utils.surface_controls import (
    DEFAULT_SIDEBAR_WIDTH,
    add_surface_map_tab,
    draw_height_map,
    fixed_width_font,
    size_sidebar,
    surface_form,
)
from orangecontrib.esrf.dabam2d.utils.surface_export import (
    UPSTREAM_OUTPUT_ERROR,
    choose_output_file,
    export_tabs,
    output_file,
    overwrites_source,
    save_and_send,
    suggest_output_file,
)
from orangecontrib.esrf.dabam2d.utils.surface_filtering import (
    FILTER_MODES,
    SPECTRUM_COLORS,
    SURFACE_LABELS,
    calculate_filter,
    filter_parameters,
    filtering_script,
)
from orangecontrib.esrf.dabam2d.utils.widget_geometry import Dabam2DWindowGeometry


class OWDabam2DSurfaceFiltering(SurfaceAnalysisInput, Dabam2DWindowGeometry, OWWidget):
    name = "Surface Filtering"
    id = "dabam2d_surface_filtering"
    description = "Analyze spatial frequencies and send a low-pass or high-pass surface"
    icon = "icons/sound-setting.png"
    priority = 1.6
    keywords = ["dabam2d", "surface", "filter", "spectrum", "psd", "frequency"]

    class Inputs:
        surface_data = Input("Surface Data", OasysSurfaceData, default=True, auto_summary=False)

    class Outputs:
        surface_data = Output("Surface Data", OasysSurfaceData, default=True, auto_summary=False)
        thickness_errors_data = Output("Thickness Errors Data", OasysThicknessErrorsData, auto_summary=False)

    CONTROL_AREA_WIDTH = DEFAULT_SIDEBAR_WIDTH
    METHODS = ("Gaussian", "Butterworth", "Ideal", "Erf")

    settings_version = 3

    @classmethod
    def migrate_settings(cls, settings, version):
        super().migrate_settings(settings, version)
        if version < 3:
            settings["savedWidgetGeometry"] = None

    method = Setting(0)
    period_x_um = Setting(100.0)
    separate_y = Setting(False)
    period_y_um = Setting(100.0)
    order = Setting(4)
    output_kind = Setting(0)
    output_path = Setting("dabam2d_metrology_filtered.h5")
    fill_nan = Setting(False)

    def __init__(self):
        super().__init__()
        self._surface = None
        self._source_path = None
        self._filtered = None
        self._calculation = SurfaceCalculation(self)
        self._calculation.finished.connect(self._filter_finished)

        size_sidebar(self)

        self.tabs_control_area, settings, self._editor = export_tabs(self.controlArea)
        button_box = oasysgui.widgetBox(
            settings, "", addSpace=False, orientation="horizontal",
        )
        self._filter_button = gui.button(button_box, self, "Filter", callback=self.filter_surface)
        self._filter_button.setStyleSheet(Styles.button_blue)

        input_box = oasysgui.widgetBox(settings, "Input")
        self._source_label = QLabel("No surface connected")
        self._source_label.setTextFormat(Qt.PlainText)
        self._source_label.setWordWrap(True)
        input_box.layout().addWidget(self._source_label)

        controls = oasysgui.widgetBox(settings, "Filtering")
        gui.comboBox(controls, self, "method", label="Method", items=list(self.METHODS),
                     orientation="horizontal", callback=self._settings_changed)
        oasysgui.lineEdit(
            controls, self, "period_x_um", "Cutoff period [µm]", valueType=float,
            orientation="horizontal", callback=self._settings_changed,
        )
        gui.checkBox(controls, self, "separate_y", "Separate Y cutoff", callback=self._settings_changed)
        self._y_box = oasysgui.widgetBox(controls)
        oasysgui.lineEdit(
            self._y_box, self, "period_y_um", "Y cutoff period [µm]", valueType=float,
            orientation="horizontal", callback=self._settings_changed,
        )
        self._order_box = oasysgui.widgetBox(controls)
        order_field = oasysgui.widgetBox(None, orientation="horizontal")
        oasysgui.lineEdit(order_field, self, "order", valueType=int, callback=self._settings_changed)
        self._order_label = QLabel("Order")
        surface_form(self._order_box).addRow(self._order_label, order_field)

        output = oasysgui.widgetBox(settings, "Output")
        gui.comboBox(output, self, "output_kind", label="Surface", items=list(SURFACE_LABELS[1:]),
                     orientation="horizontal", callback=self._update_script)
        path_row = oasysgui.widgetBox(None, orientation="horizontal")
        oasysgui.lineEdit(path_row, self, "output_path", callback=self._update_script)
        gui.button(path_row, self, "…", callback=self._select_output, width=30, autoDefault=False)
        surface_form(output).addRow("File path", path_row)
        gui.checkBox(output, self, "fill_nan", "Replace NaNs with zero on export", callback=self._update_script)
        self._save_button = gui.button(
            output, self, "Save and Send", callback=self.save_surface, autoDefault=False,
        )

        self._summary = QLabel()
        self._summary.setWordWrap(True)
        settings.layout().addWidget(self._summary)
        gui.rubber(settings)

        self._tabs = oasysgui.tabWidget(self.mainArea)
        self._maps = [add_surface_map_tab(self._tabs, label)[1] for label in SURFACE_LABELS]
        spectrum_tab = oasysgui.createTabPage(self._tabs, "Spectrum")
        self._figure = Figure(layout="constrained")
        self._canvas = FigureCanvasQTAgg(self._figure)
        spectrum_tab.layout().addWidget(self._canvas)
        self._spectrum_summary = QLabel()
        self._spectrum_summary.setWordWrap(True)
        spectrum_tab.layout().addWidget(self._spectrum_summary)

        results_tab = oasysgui.createTabPage(self._tabs, "Results")
        self._results = QPlainTextEdit()
        self._results.setReadOnly(True)
        self._results.setLineWrapMode(QPlainTextEdit.NoWrap)
        self._results.setFont(fixed_width_font())
        results_tab.layout().addWidget(self._results)

        script_tab = oasysgui.createTabPage(self._tabs, "Python Script")
        self._script = PythonScript()
        self._editor.setEnabled(False)
        self._editor.changed.connect(self._update_script)
        script_tab.layout().addWidget(self._script)
        self._settings_changed()

    @Inputs.surface_data
    def set_surface_data(self, data):
        self._set_analysis_input(data, copy_data=True)

    def _parameters(self):
        return filter_parameters(
            self.METHODS[self.method].lower(), self.period_x_um,
            self.period_y_um if self.separate_y else None, self.order,
        )

    def _settings_changed(self):
        self._calculation.invalidate()
        self._y_box.setVisible(self.separate_y)
        method = self.METHODS[self.method]
        self._order_box.setVisible(method in ("Butterworth", "Erf"))
        self._order_label.setText("Transition width [bins]" if method == "Erf" else "Order")
        self._filtered = None
        for plot in self._maps[1:]:
            plot.clear()
            plot.setGraphTitle("")
        self._figure.clear()
        self._spectrum_summary.clear()
        self._spectrum_summary.hide()
        self._canvas.draw_idle()
        self._results.clear()
        self._summary.setText("Ready to filter" if self._surface is not None else "No surface connected")
        self._update_script()

    def _update_script(self):
        enabled = self._surface is not None
        try:
            dabam = self._editor.record()
            arguments = self._parameters()
        except ValueError as error:
            self._summary.setText(str(error))
            self._script.set_code(f"# {error}\n")
            enabled = False
        else:
            output = output_file(self.output_path.strip())
            if overwrites_source(output, self._source_path):
                self._script.set_code(f"# {UPSTREAM_OUTPUT_ERROR}\n")
            else:
                self._script.set_code(filtering_script(
                    self._source_path, arguments, FILTER_MODES[self.output_kind],
                    output, self.fill_nan, dabam=dabam, center=False,
                ))
        self._filter_button.setEnabled(enabled and not self._calculation.running)

    def _show_results(self, statistics, summary):
        lines = [f"{'Figure [nm]':<14}{'PV':>14}{'PV (P99–P1)':>16}{'RMS':>18}"]
        for label, (pv, robust_pv, rms) in zip(SURFACE_LABELS, statistics):
            lines.append(f"{label:<14}{pv:>14.6g}{robust_pv:>16.6g}{rms:>18.6g}")
        self._results.setPlainText("\n".join(lines))
        self._summary.setText(summary)

    def filter_surface(self):
        if self._calculation.running:
            return
        if self._filtered is not None:
            self._tabs.setCurrentIndex(1)
            return
        try:
            if self._surface is None:
                raise ValueError("Connect a surface first.")
            self._calculation.start(calculate_filter, self._surface, self._parameters())
        except (ValueError, TypeError, RuntimeError) as error:
            self._summary.setText(str(error))
            return
        self._filter_button.setEnabled(False)
        self.setStatusMessage("Filtering surface…")

    def _filter_finished(self, future):
        self.setStatusMessage("")
        self._update_script()
        if future is None:
            return
        try:
            lowpass, highpass, spectra, statistics, summary, spectrum_summary = future.result()
            for plot, surface, label in zip(self._maps[1:], (lowpass, highpass), SURFACE_LABELS[1:]):
                draw_height_map(plot, surface, label)
            self._figure.clear()
            axes = tuple(self._figure.subplots(2, 1, sharex=True, height_ratios=(2, 1)))
            for spectrum, label, color in zip(spectra, SURFACE_LABELS, SPECTRUM_COLORS):
                viz.plot_psd_curve(spectrum, show_cumulative=True, ax=axes, label=label, color=color)
            axes[0].legend()
            self._canvas.draw_idle()
            self._spectrum_summary.setText(spectrum_summary)
            self._spectrum_summary.show()
            self._show_results(statistics, summary)
            self._filtered = lowpass, highpass
            self._tabs.setCurrentIndex(1)
        except Exception as error:
            self._summary.setText(str(error) or "Filtering failed.")

    def onDeleteWidget(self):
        self._calculation.shutdown()
        super().onDeleteWidget()

    def _select_output(self):
        start = suggest_output_file(self.output_path, self._source_path, FILTER_MODES[self.output_kind])
        path = choose_output_file(self, start)
        if path:
            self.output_path = str(output_file(path.strip()))
            self._update_script()

    def save_surface(self):
        if self._calculation.running:
            QMessageBox.information(self, "DABAM2D", "Wait for the filter to finish before saving.")
            return
        if self._filtered is None:
            QMessageBox.information(self, "DABAM2D", "Connect a surface and click Filter before saving.")
            return
        try:
            surface = self._filtered[self.output_kind]
            destination = output_file(self.output_path.strip())
            if destination is None:
                self._select_output()
                destination = output_file(self.output_path.strip())
            if destination is None:
                return
            if overwrites_source(destination, self._source_path):
                raise ValueError(UPSTREAM_OUTPUT_ERROR)
            if not save_and_send(self, destination, surface, fill_nan=self.fill_nan):
                return
            self._update_script()
        except (OSError, ValueError, TypeError, numpy.linalg.LinAlgError, RuntimeError) as error:
            QMessageBox.critical(self, "DABAM2D", str(error))
            if self.IS_DEVELOP:
                raise


add_widget_parameters_to_module(__name__)
