"""Fit an OASYS surface and send one fitted or residual map."""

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
from orangecontrib.shadow4.util.python_script import PythonScript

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
from orangecontrib.esrf.dabam2d.utils.surface_fitting import (
    calculate_fit,
    fitting_script,
    parse_modes,
)
from orangecontrib.esrf.dabam2d.utils.widget_geometry import Dabam2DWindowGeometry


class OWDabam2DSurfaceFitting(SurfaceAnalysisInput, Dabam2DWindowGeometry, OWWidget):
    name = "Surface Fitting"
    id = "dabam2d_surface_fitting"
    description = "Fit a surface and send either the model or the residual"
    icon = "icons/terrain.png"
    priority = 1.5
    keywords = ["dabam2d", "surface", "fit", "residual", "zernike", "legendre", "chebyshev"]

    class Inputs:
        surface_data = Input("Surface Data", OasysSurfaceData, default=True, auto_summary=False)

    class Outputs:
        surface_data = Output("Surface Data", OasysSurfaceData, default=True, auto_summary=False)
        thickness_errors_data = Output("Thickness Errors Data", OasysThicknessErrorsData, auto_summary=False)

    CONTROL_AREA_WIDTH = DEFAULT_SIDEBAR_WIDTH
    METHODS = ("Projection mean", "Radial mean", "Circular Zernike", "Legendre", "Chebyshev")
    BASES = ("zernike_circular", "legendre", "chebyshev")

    method = Setting(0)
    direction = Setting(2)
    modes_text = Setting("15")
    output_kind = Setting(1)
    output_path = Setting("dabam2d_metrology_fit.h5")
    fill_nan = Setting(False)

    def __init__(self):
        super().__init__()
        self._surface = None
        self._source_path = None
        self._fitted = None
        self._calculation = SurfaceCalculation(self)
        self._calculation.finished.connect(self._fit_finished)

        size_sidebar(self)

        self.tabs_control_area, settings, self._editor = export_tabs(self.controlArea)
        button_box = oasysgui.widgetBox(
            settings, "", addSpace=False, orientation="horizontal",
        )
        self._fit_button = gui.button(button_box, self, "Fit", callback=self.fit_surface)
        self._fit_button.setStyleSheet(Styles.button_blue)

        input_box = oasysgui.widgetBox(settings, "Input")
        self._source_label = QLabel("No surface connected")
        self._source_label.setTextFormat(Qt.PlainText)
        self._source_label.setWordWrap(True)
        input_box.layout().addWidget(self._source_label)

        controls = oasysgui.widgetBox(settings, "Fitting")
        gui.comboBox(controls, self, "method", label="Method", items=list(self.METHODS),
                     orientation="horizontal", callback=self._settings_changed)
        self._direction_box = oasysgui.widgetBox(controls)
        gui.comboBox(self._direction_box, self, "direction", label="Direction",
                     items=["x", "y", "both"], orientation="horizontal", callback=self._settings_changed)
        self._modes_box = oasysgui.widgetBox(controls)
        mode_edit = oasysgui.lineEdit(
            self._modes_box, self, "modes_text", "Modes", valueType=str,
            orientation="horizontal", callback=self._settings_changed,
        )
        mode_edit.setToolTip("15 fits modes 1–15. Use 1, 4, 6 for a list, or [6] for mode 6 alone.")

        output = oasysgui.widgetBox(settings, "Output")
        gui.comboBox(output, self, "output_kind", label="Surface", items=["Fit", "Residual"],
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
        self._maps = [add_surface_map_tab(self._tabs, label)[1] for label in ("Profile", "Fit", "Residual")]
        coefficient_tab = oasysgui.createTabPage(self._tabs, "Coefficients")
        self._coefficient_index = self._tabs.indexOf(coefficient_tab)
        self._figure = Figure(layout="constrained")
        self._canvas = FigureCanvasQTAgg(self._figure)
        coefficient_tab.layout().addWidget(self._canvas)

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
        self._set_analysis_input(data)

    def _parameters(self):
        if self.method == 0:
            return "projection_mean", {"axis": ("x", "y", "both")[self.direction]}
        if self.method == 1:
            return "radial_mean", {}
        return "fit_polynomial", {"basis": self.BASES[self.method - 2], "modes": parse_modes(self.modes_text)}

    def _settings_changed(self):
        self._calculation.invalidate()
        self._direction_box.setVisible(self.method == 0)
        self._modes_box.setVisible(self.method >= 2)
        self._tabs.setTabVisible(self._coefficient_index, self.method >= 2)
        self._fitted = None
        for plot in self._maps[1:]:
            plot.clear()
            plot.setGraphTitle("")
        self._figure.clear()
        self._canvas.draw_idle()
        self._results.clear()
        self._summary.setText("Ready to fit" if self._surface is not None else "No surface connected")
        self._update_script()

    def _update_script(self):
        enabled = self._surface is not None
        try:
            dabam = self._editor.record()
            function, arguments = self._parameters()
        except ValueError as error:
            self._summary.setText(str(error))
            self._script.set_code(f"# {error}\n")
            enabled = False
        else:
            output = output_file(self.output_path.strip())
            if overwrites_source(output, self._source_path):
                self._script.set_code(f"# {UPSTREAM_OUTPUT_ERROR}\n")
            else:
                self._script.set_code(fitting_script(
                    self._source_path, function, arguments, ("fit", "residual")[self.output_kind],
                    output, self.fill_nan, dabam=dabam, center=False,
                ))
        self._fit_button.setEnabled(enabled and not self._calculation.running)

    def _show_results(self, fit, polynomial, statistics, summary):
        count, finite, rows = statistics
        percentage = 100 * count / finite if finite else 0
        lines = [f"Fit coverage: {count:,} / {finite:,} finite input pixels ({percentage:.1f}%)", ""]
        if rows:
            lines.append(f"{'Figure [nm]':<14}{'PV':>14}{'PV (P99–P1)':>16}{'RMS':>18}")
            for label, (pv, robust_pv, rms) in zip(("Profile", "Fit", "Residual"), rows):
                lines.append(f"{label:<14}{pv:>14.6g}{robust_pv:>16.6g}{rms:>18.6g}")
        else:
            lines.append("No common finite samples.")
        if polynomial:
            meta = fit["meta"]
            circular = meta["basis"] == "zernike_circular"
            pair_label = "(n, m)" if circular else "(x, y) degree"
            pairs = meta["nm_pairs" if circular else "degree_pairs"]
            mode_label = "Noll" if circular else "Mode"
            lines += ["", f"{mode_label:>6}  {pair_label:<16}{'Coefficient [nm]':>20}"]
            for mode, pair, coefficient in zip(meta["modes"], pairs, meta["coefficients"]):
                lines.append(f"{mode:>6}  {str(pair):<16}{coefficient * 1e9:>20.6g}")
        self._results.setPlainText("\n".join(lines))
        self._summary.setText(f"{lines[0]}\n{summary}")

    def fit_surface(self):
        if self._calculation.running:
            return
        if self._fitted is not None:
            self._tabs.setCurrentIndex(1)
            return
        try:
            if self._surface is None:
                raise ValueError("Connect a surface first.")
            function, arguments = self._parameters()
            self._calculation.start(calculate_fit, self._surface, function, arguments)
        except (ValueError, TypeError, RuntimeError) as error:
            self._summary.setText(str(error))
            return
        self._fit_button.setEnabled(False)
        self.setStatusMessage("Fitting surface…")

    def _fit_finished(self, future):
        self.setStatusMessage("")
        self._update_script()
        if future is None:
            return
        try:
            fit, residual, polynomial, statistics, summary = future.result()
            for plot, surface, label in zip(self._maps[1:], (fit, residual), ("Fit", "Residual")):
                draw_height_map(plot, surface, label)
            if polynomial:
                self._figure.clear()
                viz.plot_polynomial_coefficients(fit, ax=self._figure.subplots())
                self._canvas.draw_idle()
            self._show_results(fit, polynomial, statistics, summary)
            self._fitted = fit, residual
            self._tabs.setCurrentIndex(1)
        except Exception as error:
            self._summary.setText(str(error) or "Fitting failed.")

    def onDeleteWidget(self):
        self._calculation.shutdown()
        super().onDeleteWidget()

    def _select_output(self):
        start = suggest_output_file(self.output_path, self._source_path, ("fit", "residual")[self.output_kind])
        path = choose_output_file(self, start)
        if path:
            self.output_path = str(output_file(path.strip()))
            self._update_script()

    def save_surface(self):
        if self._calculation.running:
            QMessageBox.information(self, "DABAM2D", "Wait for the fit to finish before saving.")
            return
        if self._fitted is None:
            QMessageBox.information(self, "DABAM2D", "Connect a surface and click Fit before saving.")
            return
        try:
            surface = self._fitted[self.output_kind]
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
