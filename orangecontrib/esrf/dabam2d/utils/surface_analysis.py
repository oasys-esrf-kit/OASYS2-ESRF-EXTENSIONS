"""Handle connected surface data in the Fitting and Filtering widgets."""

from pathlib import Path

from orangecontrib.esrf.dabam2d.utils.surface_controls import draw_height_map
from orangecontrib.esrf.dabam2d.utils.surface_io import read_surface_input


class SurfaceAnalysisInput:
    def _set_analysis_input(self, data, *, copy_data=False):
        self._surface = None
        self._source_path = None
        self._editor.setEnabled(False)
        self._editor.set_record(None)
        self._maps[0].clear()
        self._maps[0].setGraphTitle("")
        self._source_label.setToolTip("")
        self.Outputs.surface_data.send(None)
        self.Outputs.thickness_errors_data.send(None)
        if data is not None:
            try:
                if data.surface_data_file:
                    self._source_path = Path(data.surface_data_file).expanduser().absolute()
                surface, record = read_surface_input(data, self._source_path, copy_data=copy_data)
                draw_height_map(self._maps[0], surface, "Profile")
                self._editor.set_record(record)
                self._editor.setEnabled(True)
                self._surface = surface
            except (OSError, KeyError, TypeError, ValueError) as error:
                self._source_label.setText("Surface unavailable")
                self._settings_changed()
                self._summary.setText(str(error))
                return

        if self._source_path is not None:
            self._source_label.setText(self._source_path.name)
            self._source_label.setToolTip(str(self._source_path))
        elif self._surface is not None:
            self._source_label.setText("Connected surface (no saved HDF5)")
        else:
            self._source_label.setText("No surface connected")
        self._tabs.setCurrentIndex(0)
        self._settings_changed()
