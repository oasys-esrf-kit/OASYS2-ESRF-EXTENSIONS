"""Height and spectrum statistics shared by the DABAM2D widget summaries."""

import numpy

from dabam2d import fitting


def height_statistics(heights):
    """Summarize the finite height samples.

    Parameters
    ----------
    heights : numpy.ndarray
        Height samples in metres.

    Returns
    -------
    tuple of float or None
        PV, P99–P1, and RMS about the mean in nanometres, or None if no
        finite samples are available.
    """
    finite = heights[numpy.isfinite(heights)] * 1e9
    if not finite.size:
        return None

    low, high = numpy.percentile(finite, [1, 99])
    return numpy.ptp(finite), high - low, numpy.std(finite)


def format_height_statistics(heights):
    statistics = height_statistics(heights)
    labels = ("PV:", "PV99–1:", "RMS:")
    if statistics is None:
        return " · ".join(f"{label} —" for label in labels)
    return " · ".join(f"{label} {value:.4g} nm" for label, value in zip(labels, statistics))


def format_fractal_fit(surface):
    """Fit the full height map and format its Spectrum tab readout."""
    fit_surface = getattr(fitting, "fit_fractal_surface", None)
    if fit_surface is None:
        return "Full-profile fit unavailable · Update DABAM2D to enable fitting"
    try:
        fit = fit_surface(surface)
    except ValueError:
        return "Full-profile fit unavailable"

    rolloff = fit["rolloff"]
    rolloff_text = "unresolved" if rolloff is None else f"{rolloff:.4g} cycles/m"
    return (f"Full-profile fit · RMS {fit['rms'] * 1e9:.4g} nm · "
            f"PSD slope {fit['psd_slope']:.4g} · Roll-off {rolloff_text}")
