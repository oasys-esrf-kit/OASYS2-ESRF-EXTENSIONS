"""Surface filtering parameters and standalone replay."""

from math import isfinite

from dabam2d import spectral
from dabam2d.processing import filter_surface

from orangecontrib.esrf.dabam2d.utils.surface_recipe import metadata_script, surface_write_line
from orangecontrib.esrf.dabam2d.utils.surface_statistics import (
    format_fractal_fit,
    format_height_statistics,
    height_statistics,
)

FILTER_MODES = ("lowpass", "highpass")
SURFACE_LABELS = ("Profile", "Low-Pass", "High-Pass")
SPECTRUM_COLORS = ("#475569", "#21918c", "#e77728")


def filter_parameters(method, period_x_um, period_y_um, order):
    """Translate widget settings into DABAM2D filter arguments.

    Parameters
    ----------
    method : str
        Lowercase filter method.
    period_x_um : float
        X cutoff period in micrometres.
    period_y_um : float or None
        Y cutoff period in micrometres. Use None to share the X cutoff.
    order : int
        Butterworth order or error-function transition width in bins.

    Returns
    -------
    dict
        Filter keyword arguments with cutoff periods in metres.

    Raises
    ------
    ValueError
        A cutoff is nonpositive or nonfinite, or a required order is below one.
    """
    periods = (period_x_um,) if period_y_um is None else (period_x_um, period_y_um)
    if any(not isfinite(period) or period <= 0 for period in periods):
        raise ValueError("Cutoff periods must be positive and finite.")
    periods_m = tuple(period * 1e-6 for period in periods)
    arguments = {"cutoff_period": periods_m[0] if period_y_um is None else periods_m,
                 "method": method}
    if method in ("butterworth", "erf"):
        if order < 1:
            raise ValueError("Order or transition width must be at least one.")
        arguments["order"] = order
    return arguments


def filter_surfaces(surface, arguments):
    """Return the low-pass and high-pass surfaces in that order."""
    return tuple(filter_surface(surface, mode=mode, **arguments) for mode in FILTER_MODES)


def calculate_filter(surface, arguments):
    """Prepare filter results and numerical diagnostics for display.

    Returns
    -------
    lowpass, highpass : dict
        Filtered surfaces in the input units.
    spectra, statistics : tuple
        Radial PSDs and height statistics, each ordered as input, low-pass,
        and high-pass. The height statistics are in nanometres.
    summary : str
        Formatted height statistics for the input surface.
    spectrum_summary : str
        Formatted fractal fit readout for the input surface.
    """
    lowpass, highpass = filter_surfaces(surface, arguments)
    surfaces = (surface, lowpass, highpass)
    spectra = tuple(spectral.psd_radial(result) for result in surfaces)
    statistics = tuple(height_statistics(result["z"]) for result in surfaces)
    summary = format_height_statistics(surface["z"])
    spectrum_summary = format_fractal_fit(surface)
    return lowpass, highpass, spectra, statistics, summary, spectrum_summary


def filtering_script(source, arguments, selected, output, fill_nan, *, dabam=None, center=True):
    """Generate a standalone script that reproduces a filter run.

    Parameters
    ----------
    source, output : str or pathlib.Path or None
        Saved input and destination HDF5 paths. Skip writing if output is None.
    arguments : dict
        Filter keyword arguments, including cutoff periods in metres.
    selected : {'lowpass', 'highpass'}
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

    lines = ["import numpy as np", ""] if fill_nan else []
    lines.extend((
        "from dabam2d import io, processing, spectral, viz",
        "from dabam2d.metadata import DabamMetadata",
        "",
        f"profile = io.read_height_profile({str(source)!r}, axes_scale=1.0, height_scale=1.0, center={center!r})",
        "",
        f"parameters = {arguments!r}",
        "lowpass = processing.filter_surface(profile, mode='lowpass', **parameters)",
        "highpass = processing.filter_surface(profile, mode='highpass', **parameters)",
        "",
        f"surface = {selected}",
    ))
    if fill_nan:
        lines.append("surface = {**surface, 'z': np.where(np.isnan(surface['z']), 0.0, surface['z'])}")
    lines.extend(metadata_script(dabam))
    if output is not None:
        lines.append(surface_write_line(output))
    lines += [
        "",
        "results = (profile, lowpass, highpass)",
        f"labels = {SURFACE_LABELS!r}",
        f"colors = {SPECTRUM_COLORS!r}",
        "axes = None",
        "for label, color, result in zip(labels, colors, results):",
        "    _, map_ax = viz.plot_height_profile(result, aspect_ratio=True)",
        "    map_ax.set_title(label)",
        "    _, axes = viz.plot_psd_curve(spectral.psd_radial(result), show_cumulative=True,",
        "                                 ax=axes, label=label, color=color)",
        "axes[0].legend()",
        "",
        "viz.show()",
    ]
    return "\n".join(lines) + "\n"
