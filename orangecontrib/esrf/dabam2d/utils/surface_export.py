"""Common sidebar and HDF5 output for DABAM2D Save and Send widgets."""

from pathlib import Path
from tempfile import TemporaryDirectory

import numpy
from AnyQt.QtWidgets import QFileDialog, QMessageBox, QScrollArea

from dabam2d import io
from oasys2.widget import gui as oasysgui
from oasys2.widget.util.widget_objects import OasysThicknessErrorsData

from orangecontrib.esrf.dabam2d.utils.metadata_editor import MetadataEditor
from orangecontrib.esrf.dabam2d.utils.surface_recipe import Dabam2DSurfaceData, SurfaceRecipe


UPSTREAM_OUTPUT_ERROR = "Choose a different output path to preserve the upstream input."


def output_file(filename):
    """Resolve the output path and add the default suffix when needed."""
    if not filename.strip():
        return None
    path = Path(filename).expanduser().absolute()
    return path if path.suffix else path.with_suffix(".h5")


def choose_output_file(widget, start, *, title="Save as DABAM2D", file_filter="HDF5 Files (*.h5 *.hdf5)"):
    path, _ = QFileDialog.getSaveFileName(
        widget, title, start, file_filter, options=QFileDialog.DontConfirmOverwrite,
    )
    return path


def suggest_output_file(filename, source, suffix):
    if not filename.strip() and source is not None:
        return str(source.with_name(f"{source.stem}_{suffix}.h5"))
    return filename


def overwrites_source(destination, source):
    return destination is not None and source is not None and destination.resolve() == source.resolve()


def batch_destinations(folder, filenames, *, sources=()):
    """Validate the destination paths in the selected output folder."""
    folder = Path(folder).expanduser().absolute()
    if not folder.is_dir():
        raise ValueError(f"Select an existing output folder: {folder}")
    paths = [folder / filename for filename in filenames]
    if len(set(paths)) != len(paths):
        raise ValueError("The selected profiles have duplicate filenames.")
    source_paths = {source.resolve() for source in sources}
    existing_sources = [source for source in sources if source.exists()]
    for path in paths:
        if path.is_dir():
            raise ValueError(f"A directory already exists at {path}.")
        if source_paths and (path.resolve() in source_paths or
                             (path.exists() and any(path.samefile(source) for source in existing_sources))):
            raise ValueError(UPSTREAM_OUTPUT_ERROR)
    return paths


def confirm_batch_overwrite(widget, paths):
    """Confirm existing files together and return the approved replacements."""
    existing = [path for path in paths if path.exists() or path.is_symlink()]
    if not existing:
        return set()
    if len(existing) == 1:
        title = "Replace file?"
        prompt = f"Replace {existing[0]}?"
    else:
        title = "Replace files?"
        names = "\n".join(path.name for path in existing)
        prompt = f"Replace these files in {existing[0].parent}?\n\n{names}"
    if QMessageBox.question(
        widget, title, prompt, QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
    ) == QMessageBox.Yes:
        return set(existing)
    return None


def write_surface_batch(profiles, destinations, *, replace):
    """Write all profiles before publishing any of their destinations."""
    with TemporaryDirectory(dir=destinations[0].parent, prefix=".dabam2d-") as directory:
        staging = Path(directory)
        for profile, path in zip(profiles, destinations, strict=True):
            try:
                io.write_height_profile(staging / path.name, profile, dabam=profile.get("dabam"), overwrite=False)
            except (OSError, ValueError, TypeError) as error:
                raise ValueError(f"Could not save {path.name}: {error}") from error
        for path in destinations:
            pending = staging / path.name
            if path in replace:
                pending.replace(path)
            else:
                path.hardlink_to(pending)


def export_tabs(control_area):
    tabs = oasysgui.tabWidget(control_area)
    settings = oasysgui.createTabPage(tabs, "Settings")
    contributor = oasysgui.createTabPage(tabs, "DABAM2D")
    editor = MetadataEditor()
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QScrollArea.NoFrame)
    scroll.setWidget(editor)
    contributor.layout().addWidget(scroll)
    control_area.layout().setStretchFactor(tabs, 1)
    return tabs, settings, editor


def save_and_send(widget, destination, surface, *, recipe=None, fill_nan=False):
    """Use one validated contributor record for the file and both output signals."""
    path = str(destination)
    if recipe is None:
        recipe = SurfaceRecipe(source_path=path, legacy=True, dabam=widget._editor.record())
    if fill_nan:
        surface = {**surface, "z": numpy.where(numpy.isnan(surface["z"]), 0.0, surface["z"])}
    try:
        io.write_height_profile(destination, surface, dabam=recipe.dabam, overwrite=False)
    except FileExistsError:
        answer = QMessageBox.question(
            widget, "Replace file?", f"Replace {destination}?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return False
        io.write_height_profile(destination, surface, dabam=recipe.dabam, overwrite=True)

    widget.Outputs.surface_data.send(Dabam2DSurfaceData(
        xx=surface["x"], yy=surface["y"], zz=surface["z"], surface_data_file=path,
        meta=surface.get("meta"), recipe=recipe,
    ))
    widget.Outputs.thickness_errors_data.send(
        OasysThicknessErrorsData(thickness_error_profile_data_files=[path]),
    )
    widget.setStatusMessage("Saved and sent")
    return True
