"""Height statistics shared by the DABAM2D widget summaries."""

import numpy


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
