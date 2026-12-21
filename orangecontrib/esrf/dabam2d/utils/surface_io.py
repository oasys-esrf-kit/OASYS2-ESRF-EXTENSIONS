"""File I/O for surfaces shared between DABAM2D widgets."""

import numpy

from dabam2d import io


def read_surface_input(data, path, *, copy_data=False):
    """Prefer the transmitted arrays and metadata to their disk copies.

    Parameters
    ----------
    data : OasysSurfaceData
        Connected surface signal. A supplied dabam attribute takes precedence,
        including an explicit None.
    path : pathlib.Path or None
        Saved surface path used when arrays are missing or to recover metadata.
        Reading preserves the file's coordinate origin.
    copy_data : bool, optional
        Copy borrowed arrays and the surface metadata mapping.

    Returns
    -------
    surface : dict
        Surface coordinates and heights in metres, with its meta mapping.
    record : DabamMetadata or None
        Contributor metadata from the signal or the file.
    """
    surface = {"x": data.xx, "y": data.yy, "z": data.zz}
    saved = None
    if any(value is None for value in surface.values()):
        if path is None:
            raise ValueError("The input contains neither arrays nor a saved surface path.")
        saved = io.read_height_profile(path, center=False)
        surface = {key: saved[key] for key in ("x", "y", "z")}
    meta = getattr(data, "meta", None)
    if copy_data and saved is None:
        surface = {key: numpy.array(array, copy=True) for key, array in surface.items()}
    surface["meta"] = dict(meta or {}) if copy_data else meta

    if hasattr(data, "dabam"):
        record = data.dabam
    elif saved is not None:
        record = saved["dabam"]
    elif path is not None and path.is_file() and path.suffix.lower() in (".h5", ".hdf5", ".hdf"):
        record = io.read_height_profile(path, center=False)["dabam"]
    else:
        record = None
    return surface, record
