# app/models/run_metadata.py
import json

from app import db
from datetime import datetime

class RunMetadata(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    run_number = db.Column(db.Integer, index=True, unique=True)
    # Server-local wall-clock time, like end_time: what every writer sets
    # (routes/experiment.py) and what the run's files are aligned against. The
    # default was UTC once, an hour or two off from every explicit value; it
    # is the same clock now. Sent and exported with its offset (utils/times.py).
    start_time = db.Column(db.DateTime, default=datetime.now)
    end_time = db.Column(db.DateTime)
    notes = db.Column(db.Text)
    accumulated_charge = db.Column(db.Float)
    target_name = db.Column(db.String(64))
    terminal_voltage = db.Column(db.Float)
    probe_voltage = db.Column(db.Float)
    run_type = db.Column(db.String(64))
    flag = db.Column(db.String(32), default='unknown')  # 'good', 'unknown', 'bad'
    # Who started the run. The name is what is shown and what lasts: accounts
    # belong to the installation, not to this database, and can be renamed
    # away or removed while the run record stays. user_id is the account's id
    # in the accounts database (for runs taken before accounts moved there: in
    # this database's own, now unused, user table — see accounts.run_username).
    user_id = db.Column(db.Integer)
    username = db.Column(db.String(64))
    # Who stopped it: an account's name, or "server" for a stop nobody asked
    # for (a full disk, a board that failed, the server shutting down).
    stopped_by = db.Column(db.String(64))

    # The experiment's own run parameters, as JSON: {key: {value, label, type,
    # unit, description, term}} — each value with the definition it was entered
    # under (services/run_fields.py). terminal_voltage and probe_voltage above
    # are the two every run had before; their values are kept in both places.
    parameters = db.Column(db.Text)

    # What the run is called outside this database: a UUID made when the record
    # is, never changed afterwards, and written into the run directory as
    # urn:uuid:… (services/experiment_info.py). The DOI is the one a repository
    # gave the run once it was deposited there; it is recorded, not made, here.
    identifier = db.Column(db.String(36))
    doi = db.Column(db.String(255))

    # ── Acquisition provenance (FAIR) ────────────────────────────────────────
    # JSON snapshots captured at run start, so a dataset stays interpretable and
    # reproducible from its own record: what hardware took it, how it was
    # configured, and which software version produced it. Stored as JSON text so
    # the schema does not have to track the CAEN API's fields.
    board_info = db.Column(db.Text)         # list of per-board dicts (see CaenAcquisition.board_info_all)
    software_versions = db.Column(db.Text)  # dict: WebDAQ / caendaq / python / platform
    sync_mode = db.Column(db.String(32))    # 'daisy-chain' or 'independent'

    # ── JSON helpers ─────────────────────────────────────────────────────────
    # The columns hold JSON text; these keep the (de)serialisation in one place
    # and never raise on a malformed or missing value.

    def get_board_info(self):
        """Per-board hardware snapshot as a list, or [] if not recorded."""
        return self._load_json(self.board_info, default=[])

    def set_board_info(self, boards):
        self.board_info = json.dumps(boards, indent=None, default=str) if boards else None

    def get_software_versions(self):
        """Software version snapshot as a dict, or {} if not recorded."""
        return self._load_json(self.software_versions, default={})

    def set_software_versions(self, versions):
        self.software_versions = json.dumps(versions, default=str) if versions else None

    @staticmethod
    def _load_json(raw, default):
        if not raw:
            return default
        try:
            return json.loads(raw)
        except (ValueError, TypeError):
            return default
