"""Surface fitting parameters, results, and standalone replay."""

import re

import numpy

from dabam2d import fitting

from orangecontrib.esrf.dabam2d.utils.surface_recipe import metadata_script, surface_write_line
from orangecontrib.esrf.dabam2d.utils.surface_statistics import format_height_statistics, height_statistics


def parse_modes(text):
    """Parse a highest mode number or an explicit list of modes.

    Parameters
    ----------
    text : str
        A positive integer, a comma-separated sequence of distinct positive
        integers, or a bracketed list such as [6].

    Returns
    -------
    int or list of int
        The highest mode to include, or the specific modes in input order.

    Raises
    ------
    ValueError
        The text is empty or contains invalid or repeated mode numbers.
    """
    text = text.strip()
    if re.fullmatch(r"[1-9][0-9]*", text):
        return int(text)
    bracketed = text.startswith("[") and text.endswith("]")
    if bracketed:
        text = text[1:-1]
    pieces = [piece.strip() for piece in text.split(",")]
    if (bracketed or len(pieces) > 1) and all(re.fullmatch(r"[1-9][0-9]*", p) for p in pieces):
        modes = [int(p) for p in pieces]
        if len(set(modes)) == len(modes):
            return modes
    raise ValueError("Enter a highest mode (15) or distinct modes (1, 4, 6 or [6]).")


def fit_surfaces(surface, function, arguments):
    """Return the fit and residual, retaining measured heights outside the fit."""
    fit = getattr(fitting, function)(surface, **arguments)
    # A finite corner outside a circular fit is still a measured height.
    residual_z = surface["z"] - numpy.where(numpy.isfinite(fit["z"]), fit["z"], 0.0)
    return fit, {**fit, "z": residual_z}


def fit_statistics(profile, fit, residual):
    """Compare heights over the common finite fit footprint.

    Parameters
    ----------
    profile, fit, residual : dict
        Surface mappings with z arrays on the same grid, in metres.

    Returns
    -------
    count, finite : int
        Number of common finite samples and number of finite input samples.
    rows : sequence of tuple
        PV, P99–P1, and RMS about the mean in nanometres, for the input,
        fit, and residual in that order. Empty if there are no common samples.
    """
    finite = numpy.isfinite(profile["z"])
    valid = finite & numpy.isfinite(fit["z"]) & numpy.isfinite(residual["z"])
    count = int(valid.sum())
    if not count:
        return count, int(finite.sum()), ()

    rows = [height_statistics(surface["z"][valid]) for surface in (profile, fit, residual)]
    return count, int(finite.sum()), rows


def calculate_fit(surface, function, arguments):
    """Prepare the fitted surface, residual, and display diagnostics."""
    fit, residual = fit_surfaces(surface, function, arguments)
    statistics = fit_statistics(surface, fit, residual)
    summary = format_height_statistics(surface["z"])
    return fit, residual, function == "fit_polynomial", statistics, summary


def fitting_script(source, function, arguments, selected, output, fill_nan, *, dabam=None, center=True):
    """Generate a standalone script that reproduces a fit.

    Parameters
    ----------
    source, output : str or pathlib.Path or None
        Saved input and destination HDF5 paths. Skip writing if output is None.
    function : str
        Name of the fitting function in dabam2d.fitting.
    arguments : dict
        Keyword arguments for the fitting function.
    selected : {'fit', 'residual'}
        Surface to export.
    fill_nan : bool
        Replace missing heights with zero in the exported surface.
    dabam : DabamMetadata or None, optional
        Contributor metadata for the output.
    center : bool, optional
        Subtract the mean of each input coordinate axis when loading.

    Returns
    -------
    str
        Python script, or a comment if the input has no saved path.
    """
    if source is None:
        return "# A standalone replay requires the upstream saved surface file.\n"

    parameters = "".join(f", {key}={value!r}" for key, value in arguments.items())
    lines = [
        "import numpy as np",
        "",
        "from dabam2d import fitting, io, viz",
        "from dabam2d.metadata import DabamMetadata",
        "",
        f"profile = io.read_height_profile({str(source)!r}, axes_scale=1.0, height_scale=1.0, center={center!r})",
        "",
        f"fit = fitting.{function}(profile{parameters})",
        "residual_z = profile['z'] - np.where(np.isfinite(fit['z']), fit['z'], 0.0)",
        "residual = {**fit, 'z': residual_z}",
        "",
        f"surface = {selected}",
    ]
    if fill_nan:
        lines.append("surface = {**surface, 'z': np.where(np.isnan(surface['z']), 0.0, surface['z'])}")
    lines.extend(metadata_script(dabam))
    if output is not None:
        lines.append(surface_write_line(output))
    lines.extend((
        "",
        'for label, result in (("Profile", profile), ("Fit", fit), ("Residual", residual)):',
        "    _, ax = viz.plot_height_profile(result, aspect_ratio=True)",
        "    ax.set_title(label)",
        "",
    ))
    if function == "fit_polynomial":
        lines.append("viz.plot_polynomial_coefficients(fit)")
    lines.append("viz.show()")
    return "\n".join(lines) + "\n"
