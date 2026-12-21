"""Standalone replay for Profile Blender inputs and export."""

from itertools import groupby
from pathlib import Path

from orangecontrib.esrf.dabam2d.utils.surface_recipe import metadata_script, profile_load_loop, surface_write_line


def _replay_settings(surface):
    recipe = getattr(surface, "recipe", None)
    if not surface.surface_data_file and recipe and recipe.source_path and not recipe.legacy:
        return recipe.axes_scale, recipe.height_scale, recipe.operations, recipe.center
    return None


def blend_script_problem(file_paths, batch, individual):
    if not file_paths and all(surface is None for surface in (*batch, *individual)):
        return "# Add files or connect surfaces to generate the blend script.\n"
    if (any(surface is not None and not surface.surface_data_file for surface in individual)
            or any(not surface.surface_data_file and _replay_settings(surface) is None
                   for surface in batch if surface is not None)):
        return "# Use Save and Send on each connected surface to generate the blend script.\n"
    return None


def blending_script(file_paths, batch, individual, *, domain, output, dabam):
    """Generate a standalone script for the selected blend.

    Parameters
    ----------
    file_paths : sequence of str or pathlib.Path
        Directly selected surface files. Their stored origins are preserved.
    batch, individual : sequence of OasysSurfaceData or None
        Batch and individual inputs. Unsaved batch profiles use the settings
        in their recipes. None entries are skipped.
    domain : {'intersection', 'union'}
        Output domain for the registered sum.
    output : str or pathlib.Path or None
        HDF5 output path. Use None to skip writing.
    dabam : DabamMetadata or None
        Contributor metadata for the blended surface.

    Returns
    -------
    str
        Python script that loads, blends, and plots the profiles.
    """
    files = [str(Path(path).expanduser().absolute()) for path in file_paths]
    connected = (surface for surface in (*batch, *individual) if surface is not None)
    imports = ["from dabam2d import io, viz", "from dabam2d.processing import sum_profiles"]
    if dabam is not None:
        imports.append("from dabam2d.metadata import DabamMetadata")
    lines = []
    if files:
        lines.append("profiles = []")
        lines.extend(("", "paths = [", *(f"    {path!r}," for path in files), "]"))
        lines.extend(("for path in paths:", "    profiles.append(io.read_height_profile(path, center=False))"))

    for settings, surfaces in groupby(connected, key=_replay_settings):
        if settings is not None:
            imports[0] = "from dabam2d import io, processing, viz"
            if lines:
                lines.append("")
            paths = [surface.recipe.source_path for surface in surfaces]
            axes_scale, height_scale, operations, center = settings
            lines.extend(profile_load_loop(
                paths, axes_scale, height_scale, operations, center=center, initialize=not lines,
            ))
            continue

        if not lines:
            lines.append("profiles = []")
        for surface in surfaces:
            path = str(Path(surface.surface_data_file).expanduser().absolute())
            lines.extend(("", f"profiles.append(io.read_height_profile({path!r}, center=False))"))

    lines.extend(("", f"blend = sum_profiles(profiles, domain={domain!r})"))
    lines.extend(metadata_script(dabam, target="blend"))
    if output is not None:
        lines.extend(("", surface_write_line(output, surface="blend")))
    lines.extend(("", "viz.plot_height_profile(blend, aspect_ratio=False)", "viz.show()", ""))
    return "\n".join([*imports, "", *lines])
