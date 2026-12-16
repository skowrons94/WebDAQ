# app/__init__.py
import gzip

from flask import Flask
from flask_sqlalchemy import SQLAlchemy
from flask_migrate import Migrate
from flask_jwt_extended import JWTManager
from flask_cors import CORS
from config import Config

db = SQLAlchemy()
migrate = Migrate()
jwt = JWTManager()

# Histograms dominate the traffic: one energy spectrum is 32768 bins of JSON
# (~100 kB) and a PSD map is the same again, fetched every couple of seconds for
# every channel on display. The payload is mostly zeros and short repeated
# numbers, so it compresses 30–130x — worth doing on any link, and the
# difference between usable and not over the VPN.
_COMPRESS_MIN_BYTES = 4096
_COMPRESSIBLE = ('application/json', 'text/')


def _compress_response(response):
    """gzip large JSON/text responses when the client accepts it."""
    from flask import request

    if 'gzip' not in (request.headers.get('Accept-Encoding') or '').lower():
        return response
    if response.direct_passthrough or response.status_code >= 300:
        return response
    if 'Content-Encoding' in response.headers:
        return response

    content_type = (response.content_type or '')
    if not any(content_type.startswith(kind) for kind in _COMPRESSIBLE):
        return response
    if response.content_length is not None and response.content_length < _COMPRESS_MIN_BYTES:
        return response

    data = response.get_data()
    if len(data) < _COMPRESS_MIN_BYTES:
        return response

    # Level 5: the remaining levels buy a few percent for noticeably more CPU,
    # and this runs on the machine that is also taking the data.
    response.set_data(gzip.compress(data, 5))
    response.headers['Content-Encoding'] = 'gzip'
    response.headers['Content-Length'] = response.content_length
    response.headers.add('Vary', 'Accept-Encoding')
    return response

def create_app(config_class=Config):
    app = Flask(__name__)
    app.config.from_object(config_class)

    # What belongs to the installation rather than to this measurement
    # directory: the accounts, and the key that signs their sessions.
    from app.utils import instance
    if not app.config.get('SECRET_KEY'):
        app.config['SECRET_KEY'] = instance.secret_key()
    if not app.config.get('JWT_SECRET_KEY'):
        app.config['JWT_SECRET_KEY'] = app.config['SECRET_KEY']
    binds = dict(app.config.get('SQLALCHEMY_BINDS') or {})
    binds.setdefault('accounts', instance.accounts_database_uri())
    app.config['SQLALCHEMY_BINDS'] = binds

    # Path numbers (runs, boards, entries) are at most 2^31-1: a larger one is
    # no such page (404), never an overflow deep in the run database.
    from werkzeug.routing import IntegerConverter as _IntegerConverter
    from app.utils.inputs import MAX_INDEX as _MAX_INDEX, InputError as _InputError

    class IntegerConverter(_IntegerConverter):
        # Keeps werkzeug's class name: tools that look at a rule's converters
        # (the route tests) still recognise it as the int converter.
        def __init__(self, map, fixed_digits=0, min=None, max=None, signed=False):
            super().__init__(map, fixed_digits=fixed_digits, min=min,
                             max=_MAX_INDEX if max is None else max, signed=signed)

    app.url_map.converters['int'] = IntegerConverter
    # A request field that cannot be taken (app/utils/inputs.py): 400, naming it.
    app.register_error_handler(_InputError, lambda e: e.response())

    @app.before_request
    def _json_bodies_are_objects():
        # Every route that reads a JSON body reads an object. A list, a string
        # or a number would otherwise reach `.get()` and answer 500.
        from flask import request as _request, jsonify as _jsonify
        if _request.method in ('POST', 'PUT', 'PATCH', 'DELETE') and _request.is_json:
            body = _request.get_json(silent=True)
            if body is not None and not isinstance(body, dict):
                return _jsonify({'message': 'The request body must be a JSON object.',
                                 'error': 'The request body must be a JSON object.'}), 400

    db.init_app(app)
    migrate.init_app(app, db)
    jwt.init_app(app)
    # Refusals worded as every other route's ({"message"}, as doc/api.md says),
    # with the library's own "msg" kept for scripts that read it.
    from flask import jsonify as _jsonify

    def _no_session(reason, status=401):
        return _jsonify({'message': reason, 'msg': reason}), status

    jwt.unauthorized_loader(lambda reason: _no_session('Log in first (no session or API token was sent).'))
    jwt.invalid_token_loader(lambda reason: _no_session(f'This session is not valid ({reason}). Log in again.', 422))
    jwt.expired_token_loader(lambda header, payload: _no_session('This session has ended. Log in again.'))
    CORS(app, origins=app.config.get('CORS_ORIGINS', '*'))

    from app.models import user as _user_model  # noqa: F401  (registers the accounts table)
    from app.services import accounts
    try:
        for action in accounts.ensure_ready(app):
            app.logger.warning(f'Accounts: {action}')
        with app.app_context():
            if accounts.setup_required():
                app.logger.warning(
                    'No account exists yet. Open the page on this computer to create the '
                    'administrator; from another computer it asks for the setup code '
                    f'{accounts.setup_code()}. (Or, in a terminal: python '
                    'server/scripts/users.py add <name>.)')
    except Exception as e:
        # Say it here, where the cause is: otherwise it shows up as every
        # login failing.
        app.logger.error(f'The accounts database could not be prepared '
                         f"({binds['accounts']}): {e}")

    # A measurement directory new to this installation starts from the
    # laboratory's template (services/site.py). Before the routes are
    # imported: several of them read conf/ as they load.
    from app.services import site as site_settings
    for name in site_settings.apply_template():
        app.logger.info(f'conf/{name} taken from the experiment template')

    # An experiment without a list of run parameters: one from before the
    # list keeps the two voltages every run then had, a new one starts with
    # none (services/run_fields.py). After the template, which may bring a list.
    from app.services import run_fields as _run_fields
    try:
        with app.app_context():
            from sqlalchemy import inspect as _inspect
            from app.models.run_metadata import RunMetadata as _RunMetadata
            # A database that has no run table yet (it is made after this,
            # main.py) has no runs: that is a new experiment, and has to be
            # decided now, before its first run makes it look like an old one.
            if not _inspect(db.engine).has_table(_RunMetadata.__table__.name):
                _has_runs = False
            else:
                _has_runs = db.session.query(_RunMetadata.id).first() is not None
    except Exception as e:
        _has_runs = None             # the database cannot be asked: decide at the next start
        app.logger.warning(f'The run parameters of this experiment are not decided yet: the run '
                           f'database could not be read ({e})')
    if _run_fields.ensure_file(_has_runs) == 'legacy':
        app.logger.info('conf/run_fields.json written: this experiment keeps the terminal and probe voltage')

    from app.routes import site as site_routes
    app.register_blueprint(site_routes.bp)
    # Whether a newer release exists (administrators; services/updates.py).
    from app.routes import updates as updates_routes
    app.register_blueprint(updates_routes.bp)

    # The experiments this installation knows, and opening another one
    # (administrators; services/experiments.py).
    from app.routes import experiments as experiments_routes
    app.register_blueprint(experiments_routes.bp)

    # Backups of the experiment: list, make, download (administrators).
    from app.routes import backup as backup_routes
    app.register_blueprint(backup_routes.bp)

    # One blueprint 'experiment' (boards/routes.py) holds the board, run and
    # experiment routes under /experiment/.
    from app.routes import auth, experiment, stats, calib, histograms, data, elog, grafana, notifications, coincidences, monitoring, analysis  # noqa: F401
    from app.readers.current import routes as current_routes
    from app.runs import routes as run_routes
    from app.boards import routes as board_routes, routes_caen, routes_sis3316
    from app.routes import autotune
    app.register_blueprint(autotune.bp)
    app.register_blueprint(auth.bp)
    app.register_blueprint(run_routes.bp)
    app.register_blueprint(stats.bp)
    app.register_blueprint(calib.bp)
    app.register_blueprint(current_routes.bp)
    app.register_blueprint(routes_caen.bp)
    app.register_blueprint(histograms.bp)
    # Read-side access to completed runs (the Data dashboard).
    app.register_blueprint(data.bp)
    # Near-line analysis workflows over converted runs (the Analysis page).
    app.register_blueprint(analysis.bp)
    # The logbook's own entries, timeline and export.
    from app.logbook import routes as logbook_routes
    app.register_blueprint(logbook_routes.bp)
    # Getting data out: datasets of chosen runs, written in the background;
    # and depositing them in a repository (Zenodo), which gives them a DOI.
    from app.routes import exports as exports_routes, deposits as deposits_routes
    app.register_blueprint(exports_routes.bp)
    app.register_blueprint(deposits_routes.bp)
    from app.services import exports as export_jobs, deposits as deposit_jobs
    export_jobs.init_app(app)
    deposit_jobs.init_app(app)
    # PSI ELOG logbook (reading and posting entries).
    app.register_blueprint(elog.bp)
    # Grafana alert rules (the Alerts page and run-linked alerts).
    app.register_blueprint(grafana.bp)
    # Finding the Graphite and Grafana servers (Settings → Monitoring).
    app.register_blueprint(monitoring.bp)
    # Values sent to WebDAQ's own store of rates and trends, and its status.
    from app.routes import metrics as metrics_routes
    app.register_blueprint(metrics_routes.bp)
    # Notification transports (Telegram, Zulip) and the alert rules.
    app.register_blueprint(notifications.bp)
    # Struck SIS3316 boards: settings and on-board utilities.
    app.register_blueprint(routes_sis3316.bp)
    # Digitizer drivers: which there are, and the settings of a driver's board.
    app.register_blueprint(board_routes.bp)
    # Online coincidences: the gates and their spectra.
    app.register_blueprint(coincidences.bp)
    # Many live-data GETs in one request (the browser's live cache, lib/live.ts).
    from app.routes import live as live_routes
    app.register_blueprint(live_routes.bp)
    # The warnings each person has hidden for a while.
    from app.routes import snoozes as snoozes_routes
    app.register_blueprint(snoozes_routes.bp)

    # The audit trail, read (who did what: operators and administrators).
    from app.routes import audit as audit_routes
    app.register_blueprint(audit_routes.bp)

    # The setup guide of a new installation, and demo mode (simulated boards).
    from app.routes import setup as setup_routes
    app.register_blueprint(setup_routes.bp)

    # The System page (what is wrong, what to do) and the support bundle.
    from app.routes import diagnostics as diagnostics_routes
    app.register_blueprint(diagnostics_routes.bp)

    # Slow control: gauges and pumps on serial ports.
    from app.readers.slow_control import routes as slow_control_routes
    app.register_blueprint(slow_control_routes.bp)

    # Every route needs a session unless utils/jwt_utils.py lists it as public.
    from app.utils.jwt_utils import require_session
    app.before_request(require_session)

    # A body is a JSON object on every route that takes one. Checked once here:
    # a list or a bare string would otherwise reach code written for a
    # dictionary and come back as a server error instead of a refusal.
    from flask import request, jsonify
    from werkzeug.exceptions import BadRequest, UnsupportedMediaType

    @app.before_request
    def json_bodies_are_objects():
        if request.method in ('POST', 'PUT', 'PATCH', 'DELETE') and request.is_json:
            body = request.get_json(silent=True)
            if body is not None and not isinstance(body, dict):
                return jsonify({'message': 'The request body must be a JSON object.',
                                'error': 'The request body must be a JSON object.'}), 400

    @app.errorhandler(BadRequest)
    @app.errorhandler(UnsupportedMediaType)
    def refused_request(e):
        # In the form every page reads, not werkzeug's HTML.
        return jsonify({'message': e.description, 'error': e.description}), e.code

    # The pages, where this server serves them itself (routes/ui.py). Last:
    # it takes every address nothing above claimed.
    from app.routes import ui
    app.register_blueprint(ui.bp)
    if ui.ui_dir():
        app.logger.info(f'Serving the web interface from {ui.ui_dir()}')

    app.after_request(_compress_response)

    # Every request that changes something is written to the audit trail
    # (services/audit.py). Registered after the compression so that it runs
    # before it, and sees the answer as the route gave it.
    from app.services import audit as audit_trail
    audit_trail.init_app(app)

    # For the threads that start and stop runs without a request (auto-restart).
    from app.runs import controller as run_controller
    run_controller.set_flask_app(app)

    return app