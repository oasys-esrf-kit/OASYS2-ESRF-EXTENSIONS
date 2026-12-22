"""Retrieval, export and standalone replay for DABAM2D catalog entries."""

from datetime import datetime, timezone
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from dabam2d import io
from dabam2d.catalog import load_profile
from orangecontrib.esrf.dabam2d.utils.surface_recipe import Dabam2DSurfaceData, SurfaceRecipe, surface_write_line


def build_date_label(catalog):
    statistics = catalog.get("statistics")
    stamp = statistics.get("build_date") if isinstance(statistics, dict) else None
    unavailable = "Database build date unavailable"
    if not isinstance(stamp, str):
        return unavailable
    try:
        built = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return unavailable
    if built.tzinfo is None:
        return f"Database built {built:%Y-%m-%d}"
    return f"Database built {built.astimezone(timezone.utc):%Y-%m-%d %H:%M:%S} UTC"


def validate_entries(entries):
    """Check fields used for selection, numerical sorting and statistics."""
    ids = set()
    for entry in entries:
        identifier = entry.get("id")
        if type(identifier) not in (str, int) or identifier == "" or identifier in ids:
            raise ValueError("Catalog entries require unique IDs.")
        ids.add(identifier)
        if not isinstance(entry.get("OPTIC"), (str, type(None))) or not isinstance(entry.get("path"), str):
            raise ValueError(f"{identifier} has an invalid optic or profile path.")
        values = [entry.get(key) for key in ("RM", "RS", "WIDTH", "LENGTH")]
        for key in ("HEIGHT", "SLOPE_X", "SLOPE_Y"):
            stats = entry.get(key)
            if stats is not None:
                if not isinstance(stats, dict):
                    raise ValueError(f"{identifier} has invalid {key} statistics.")
                values.extend(stats.get(field) for field in ("PV", "RMS", "PV99_1"))
        for value in values:
            if value is not None and (type(value) not in (int, float) or not isfinite(value)):
                raise ValueError(f"{identifier} has an invalid dimension or statistic.")


def catalog_row_values(entry):
    """Return table values with dimensions in millimetres and RMS in nanometres."""
    rms = (entry.get("HEIGHT") or {}).get("RMS")
    values = [entry.get(key) for key in ("id", "OPTIC", "SURFACE_SHAPE", "SUBSTRATE", "RM", "RS")]
    for value, factor in ((entry.get("WIDTH"), 1e3), (entry.get("LENGTH"), 1e3), (rms, 1e9)):
        values.append(None if value is None else value * factor)
    values.extend((entry.get("FACILITY"), entry.get("DATA_ORIGIN")))
    return values


def metadata_text(entry):
    """Align the catalog fields and map statistics for the Results font."""
    lines = [f"Profile: {entry['id']}", ""]

    def fields(items):
        for label, key in items:
            value = entry.get(key)
            lines.append(f"{label + ':':<20}{'—' if value is None else value}")

    fields([
        ("Optic", "OPTIC"), ("Surface shape", "SURFACE_SHAPE"), ("Data origin", "DATA_ORIGIN"),
        ("Substrate", "SUBSTRATE"), ("Coating", "COATING"),
        ("RM [m]", "RM"), ("RS [m]", "RS"), ("Thickness [m]", "THICK"),
        ("Focus direction", "FOCUS_DIR"), ("Width [m]", "WIDTH"), ("Length [m]", "LENGTH"),
    ])
    lines.append("")
    fields([
        ("Facility", "FACILITY"), ("Instrument", "INSTRUMENT"),
        ("Scan date", "SCAN_DATE"), ("Fabrication date", "FABRICATION_DATE"),
        ("Polishing", "POLISHING"), ("Added by", "USER_ADDED_BY"),
        ("Reference", "USER_REFERENCE"),
    ])
    lines.extend(["", f"{'Quantity':<16}{'PV':>14}{'PV (P99–P1)':>16}{'RMS':>18}"])
    for key, label, factor in (
        ("HEIGHT", "Height [nm]", 1e9),
        ("SLOPE_X", "X slope [µrad]", 1e6), ("SLOPE_Y", "Y slope [µrad]", 1e6),
    ):
        stats = entry.get(key) or {}
        values = []
        for field in ("PV", "PV99_1", "RMS"):
            value = stats.get(field)
            values.append("—" if value is None else f"{value * factor:.6g}")
        lines.append(f"{label:<16}{values[0]:>14}{values[1]:>16}{values[2]:>18}")
    return "\n".join(lines)


def retrieve_profiles(source, entries):
    """Return the requested catalog records and their validated profiles in order."""
    loaded = []
    for entry in entries:
        try:
            profile = load_profile(source, entry)
            if profile["dabam"].OPTIC != entry["OPTIC"]:
                raise ValueError("The profile optic differs from the selected catalog entry.")
            for axis, key in (("x", "WIDTH"), ("y", "LENGTH")):
                span = entry.get(key)
                if span is not None and not np.isclose(np.ptp(profile[axis]), span, rtol=1e-10, atol=0):
                    raise ValueError(f"Profile {key.lower()} differs from the summary. Refresh the database.")
        except (OSError, ValueError, TypeError) as error:
            raise ValueError(f"{entry['id']}: {error}") from error
        loaded.append((entry, profile))
    return loaded


def catalog_destinations(folder, filenames):
    """Validate the destination paths in the selected output folder."""
    folder = Path(folder).expanduser().absolute()
    if not folder.is_dir():
        raise ValueError(f"Select an existing output folder: {folder}")
    paths = [folder / filename for filename in filenames]
    if len(set(paths)) != len(paths):
        raise ValueError("The selected profiles have duplicate filenames.")
    for path in paths:
        if path.is_dir():
            raise ValueError(f"A directory already exists at {path}.")
    return paths


def save_catalog_profiles(profiles, destinations, *, replace, fill_nan):
    """Save profiles and return their file-backed OASYS surface data."""
    batch = []
    # Finish writing all HDF5 files before replacing any existing copies.
    with TemporaryDirectory(dir=destinations[0].parent, prefix=".dabam2d-") as directory:
        staging = Path(directory)
        for profile, path in zip(profiles, destinations, strict=True):
            surface = profile
            if fill_nan:
                surface = {**profile, "z": np.where(np.isnan(profile["z"]), 0.0, profile["z"])}
            metadata = surface["dabam"]
            try:
                io.write_height_profile(staging / path.name, surface, dabam=metadata, overwrite=False)
            except (OSError, ValueError, TypeError) as error:
                raise ValueError(f"Could not save {path.name}: {error}") from error
            batch.append(Dabam2DSurfaceData(
                xx=surface["x"], yy=surface["y"], zz=surface["z"], surface_data_file=str(path),
                meta=surface.get("meta"), recipe=SurfaceRecipe(source_path=str(path), legacy=True, dabam=metadata),
            ))
        for path in destinations:
            pending = staging / path.name
            if path in replace:
                pending.replace(path)
            else:
                path.hardlink_to(pending)
    return batch


def catalog_script(source, filters, entries, output, fill_nan=False):
    """Generate a standalone replay of the catalog search and retrieval.

    Parameters
    ----------
    source : str or pathlib.Path
        Catalog URL or local JSON path.
    filters : dict
        Keyword arguments for the catalog search.
    entries : sequence of dict
        Retrieved catalog records in retrieval order. The replay uses their IDs.
    output : pathlib.Path or None
        Output file for one profile or output folder for a batch.
    fill_nan : bool, optional
        Replace missing heights with zero in the exported surface.

    Returns
    -------
    str
        Python script that replays the search and any selected profile.
    """
    lines = ["from dabam2d import io, viz",
             "from dabam2d.catalog import filter_catalog, load_catalog, load_profile", "",
             f"source = {str(source)!r}", "catalog = load_catalog(source)"]
    arguments = "".join(f", {key}={value!r}" for key, value in filters.items())
    lines.append(f"matches = filter_catalog(catalog{arguments})")
    if entries:
        lines.extend(["", "entries = {item['id']: item for item in catalog['profiles']}"])
    if len(entries) == 1:
        entry, = entries
        lines.append(f"profile = load_profile(source, entries[{entry['id']!r}])")
        if output is not None:
            exported = "profile"
            if fill_nan:
                lines[:0] = ["import numpy as np", ""]
                lines.append('surface = {**profile, "z": np.where(np.isnan(profile["z"]), 0.0, profile["z"])}')
                exported = "surface"
            lines.append(surface_write_line(output, surface=exported, metadata='profile["dabam"]'))
        lines.extend(["", "viz.plot_height_profile(profile, aspect_ratio=True)", "viz.show()"])
    elif entries:
        ids = [entry["id"] for entry in entries]
        lines.extend([f"selected_ids = {ids!r}",
                      "profiles = [load_profile(source, entries[identifier]) for identifier in selected_ids]"])
        if output is not None:
            lines[:0] = ["from pathlib import Path", ""]
            lines.extend(["", f"folder = Path({str(output)!r})",
                          "for identifier, profile in zip(selected_ids, profiles):",
                          "    surface = profile"])
            if fill_nan:
                lines[:0] = ["import numpy as np", ""]
                lines.append('    surface = {**profile, "z": np.where(np.isnan(profile["z"]), 0.0, profile["z"])}')
            lines.extend(['    destination = folder / entries[identifier]["path"]',
                          '    io.write_height_profile(destination, surface, dabam=profile["dabam"], overwrite=True)'])
    return "\n".join(lines) + "\n"
