"""Keep the portable run-directory metadata snapshot in sync with SQLite.

SQLite remains the application's live source of truth, while ``metadata.json``
makes a copied or archived run directory self-describing.  Every metadata
mutation should call :func:`sync_run_metadata_file` after its database commit.
"""

import json
import logging
import os
import tempfile
from datetime import datetime
from typing import Any, Dict, List, Optional

from . import demo
from ..runs import files as run_files
from ..utils.files import replace as replace_file

logger = logging.getLogger(__name__)

# 2: "Parameters" — the experiment's run parameters, each with its label, unit,
#    description and vocabulary term; "User"; units for the fixed quantities.
# 3: "Identifier" (and "DOI" once the run has one), and "Experiment": which
#    experiment the run is of, its creators and its licence. Nothing removed.
# 4: "Logbook Entries": the logbook entries that refer to the run. Nothing removed.
# 5: "Terminal Voltage" / "Probe Voltage" only for a run that has them; times
# with their offset from UTC; "Installation".
# Also 5: "Citation": the sentence to cite the run with (services/citation.py).
METADATA_SCHEMA_VERSION = 5
METADATA_FILENAME = "metadata.json"
# The same description for other people's tools (services/ro_crate.py).
CRATE_FILENAME = "ro-crate-metadata.json"


def _isoformat(value: Optional[datetime]) -> Optional[str]:
    # Run times are the server's local time; written with their offset from
    # UTC, so the file says which clock it is (utils/times.py).
    from ..utils.times import local_iso
    return local_iso(value)


def _artifact_role(name: str) -> str:
    if run_files.is_raw_data(name):   # .caendat, the SIS3316's .h5, a driver's files
        return "raw-data"
    if name.endswith(".root"):
        return "root"
    if name == run_files.CURRENT_FILE:
        return "beam-current"
    if name in ("stats.csv", run_files.ROI_HISTORY_FILE):
        return "statistics"
    if name.endswith(".json"):
        return "board-configuration"
    return "other"


def _artifact_manifest(directory: str) -> List[Dict[str, Any]]:
    """Describe every run artifact other than the manifest file itself."""
    artifacts: List[Dict[str, Any]] = []
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return artifacts

    for name in names:
        path = os.path.join(directory, name)
        if name == METADATA_FILENAME or name.startswith(".metadata."):
            continue
        if name == CRATE_FILENAME or name.startswith(".ro-crate."):
            continue
        if not os.path.isfile(path):
            continue
        try:
            size = os.path.getsize(path)
        except OSError:
            size = 0
        artifacts.append({
            "Name": name,
            "Role": _artifact_role(name),
            "Bytes": size,
        })
    return artifacts


def _started_by(run_metadata) -> Optional[str]:
    """Who started the run, by name — also for a run recorded before the name was kept."""
    name = getattr(run_metadata, "username", None)
    if name:
        return name
    try:
        from .accounts import run_username
        return run_username(run_metadata)
    except Exception:
        return None


def _installation() -> Dict[str, Any]:
    try:
        from . import site
        settings = site.load()
    except Exception:
        return {}
    out = {"Name": settings.get("name")}
    if settings.get("organisation"):
        out["Organisation"] = settings["organisation"]
    return out


def _legacy_voltages(run_metadata) -> Dict[str, Any]:
    out = {}
    for name, column in (("Terminal Voltage", "terminal_voltage"), ("Probe Voltage", "probe_voltage")):
        value = getattr(run_metadata, column, None)
        if value is not None:
            out[name] = value
    return out


def _parameters(run_metadata) -> List[Dict[str, Any]]:
    from . import run_fields
    try:
        recorded = run_fields.entries(run_metadata)
    except Exception:
        logger.exception("Could not read the parameters of run %s", run_metadata.run_number)
        return []
    out = []
    for key, entry in recorded.items():
        item = {"Key": key, "Label": entry.get("label", key), "Value": entry.get("value"),
                "Type": entry.get("type")}
        for source, name in (("unit", "Unit"), ("description", "Description"), ("term", "Term")):
            if entry.get(source):
                item[name] = entry[source]
        out.append(item)
    return out


def _identity(run_metadata) -> Dict[str, Any]:
    """
    What the run is called outside this directory, and what it belongs to.

    Never raises: a run is recorded whatever state the description is in.
    """
    from . import experiment_info
    try:
        identifier = experiment_info.urn(experiment_info.run_identifier(run_metadata))
    except Exception:
        logger.exception("Could not read the identifier of run %s", run_metadata.run_number)
        identifier = None
    identity: Dict[str, Any] = {"Identifier": identifier}
    doi = getattr(run_metadata, "doi", None)
    if doi:
        identity["DOI"] = doi
    identity["Experiment"] = experiment_info.summary()
    return identity


def _citation(snapshot: Dict[str, Any]) -> Optional[str]:
    """How the run is cited: as the deposited dataset its DOI names, where it has one. Never raises."""
    try:
        from . import citation
        deposit = None
        if snapshot.get("DOI"):
            try:
                from . import deposits
                deposit = deposits.metadata_for_doi(snapshot["DOI"])
            except Exception:
                deposit = None
        return citation.for_run(snapshot, deposit)
    except Exception:
        logger.exception("Could not write the citation of run %s", snapshot.get("Run Number"))
        return None


def _logbook_entries(run_metadata) -> List[Dict[str, Any]]:
    """What the logbook says about this run besides its notes. Never raises."""
    try:
        from flask import has_app_context
        if not has_app_context():
            # A record written outside the server (a script, a test of the file
            # alone) has no database to ask.
            return []
        from . import logbook
        return logbook.entries_for_run(run_metadata.run_number)
    except Exception:
        logger.exception("Could not read the logbook entries of run %s", run_metadata.run_number)
        return []


def build_run_metadata_snapshot(run_metadata, directory: Optional[str] = None) -> Dict[str, Any]:
    """Build the complete, versioned metadata document for one run."""
    directory = directory or run_files.run_dir(run_metadata.run_number)
    artifacts = _artifact_manifest(directory)

    by_role: Dict[str, List[str]] = {}
    for artifact in artifacts:
        by_role.setdefault(artifact["Role"], []).append(artifact["Name"])

    duration = None
    if run_metadata.start_time and run_metadata.end_time:
        duration = round(
            (run_metadata.end_time - run_metadata.start_time).total_seconds(), 3)

    snapshot = {
        "Schema Version": METADATA_SCHEMA_VERSION,
        "Updated At": datetime.now().astimezone().isoformat(),
        "Run Number": run_metadata.run_number,
        # True for a run of demo or test mode: no hardware was read, and these
        # are not measured data (services/demo.py). Always present, so a
        # reader never has to guess from its absence.
        "Simulated": demo.record_is_simulated(run_metadata.get_software_versions()),
        # "Identifier": urn:uuid:… of this run; "DOI" where it has one;
        # "Experiment": identifier, title, creators, licence, DOI, funding
        # (services/experiment_info.py).
        **_identity(run_metadata),
        # The installation the run was taken with, as it names itself
        # (Settings → Installation); "Organisation" only where one is set.
        "Installation": _installation(),
        "Start Time": _isoformat(run_metadata.start_time),
        "Stop Time": _isoformat(run_metadata.end_time),
        "Duration (s)": duration,
        # The two parameters every run had before the list was the
        # experiment's own, where readers of the earlier format look for
        # them. Only for a run that has them: an experiment without a
        # terminal does not get a "Terminal Voltage" in its files.
        **_legacy_voltages(run_metadata),
        "Run Type": run_metadata.run_type,
        "Target Name": run_metadata.target_name,
        "Accumulated Charge": run_metadata.accumulated_charge,
        # What the experiment chose to record with each run. Self-describing:
        # every value comes with the definition it was entered under, so this
        # file alone says what the numbers are (services/run_fields.py).
        # "Terminal Voltage" and "Probe Voltage" above, where a run has them,
        # are kept for readers of the earlier format; their units are here.
        "Parameters": _parameters(run_metadata),
        "Units": {"Duration (s)": "s", "Accumulated Charge": "uC",
                  "Start Time": "ISO 8601, local time with its offset from UTC",
                  "Stop Time": "ISO 8601, local time with its offset from UTC"},
        "User ID": run_metadata.user_id,
        "User": _started_by(run_metadata),
        # Who stopped it: an account, or "server" for a stop nobody asked for.
        "Stopped By": getattr(run_metadata, 'stopped_by', None),
        "Notes": run_metadata.notes,
        # The logbook entries written about this run (services/logbook.py):
        # identifier, time (UTC), author, type, subject, text, tags and the
        # names of their attachments, which stay in the experiment's logbook/.
        "Logbook Entries": _logbook_entries(run_metadata),
        "Flag": run_metadata.flag,
        "Acquisition": {
            "Synchronisation": run_metadata.sync_mode or "independent",
            "Software": run_metadata.get_software_versions(),
            "Boards": run_metadata.get_board_info(),
        },
        "Files": {
            # Keep the original keys for readers of the earlier unversioned
            # metadata format, and add the other run artifacts alongside them.
            "Data": by_role.get("raw-data", []),
            "Board Configuration": by_role.get("board-configuration", []),
            "Current": by_role.get("beam-current", []),
            "Statistics": by_role.get("statistics", []),
            "ROOT": by_role.get("root", []),
            "Other": by_role.get("other", []),
            "Metadata": METADATA_FILENAME,
            "RO-Crate": CRATE_FILENAME,
            "Total Artifact Bytes": sum(item["Bytes"] for item in artifacts),
            "Manifest": artifacts,
        },
    }
    # After the rest: the sentence is made of the run's own record.
    snapshot["Citation"] = _citation(snapshot)
    return snapshot


def sync_run_metadata_file(run_metadata) -> bool:
    """Atomically replace a run's ``metadata.json`` with its current snapshot.

    A missing run directory is legitimate for old database-only records, so it
    is logged and reported to the caller without creating a misleading empty
    dataset.  ``os.replace`` ensures readers see either the previous complete
    JSON document or the new one, never a half-written file.
    """
    directory = run_files.run_dir(run_metadata.run_number)
    if not os.path.isdir(directory):
        logger.warning(
            "Cannot update metadata.json for run %s: %s does not exist",
            run_metadata.run_number,
            directory,
        )
        return False

    temp_path = None
    try:
        snapshot = build_run_metadata_snapshot(run_metadata, directory)
        fd, temp_path = tempfile.mkstemp(
            prefix=".metadata.", suffix=".tmp", dir=directory, text=True)
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(snapshot, output, indent=4, ensure_ascii=False)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        # mkstemp makes the file 0600: give it the mode any new file gets, so
        # other accounts (analysis, RUReader run by someone else) can read it.
        from ..utils.board_files import _umask
        os.chmod(temp_path, 0o666 & ~_umask())
        replace_file(temp_path, os.path.join(directory, METADATA_FILENAME))
        # After metadata.json, which the crate lists with its size. Its own
        # failure is logged there and is not this file's.
        from . import ro_crate
        ro_crate.write(snapshot, directory)
        return True
    except Exception as e:
        logger.exception(
            "Could not update metadata.json for run %s", run_metadata.run_number)
        from . import run_records
        run_records.failed(run_metadata.run_number, METADATA_FILENAME, e)
        return False
    finally:
        if temp_path and os.path.exists(temp_path):
            try:
                os.unlink(temp_path)
            except OSError:
                logger.warning("Could not remove temporary metadata file %s", temp_path)
