# app/routes/site.py
"""The installation's own settings (services/site.py): name, modules, template."""
from flask import Blueprint, jsonify, request, send_file

from ..services import site
from ..utils.jwt_utils import installation_admin_required, jwt_required_custom

bp = Blueprint('site', __name__)


@bp.errorhandler(site.SiteError)
def _site_error(error):
    return jsonify({'message': str(error)}), 400


@bp.route('/site', methods=['GET'])
def get_site():
    """Public: the login page shows the name, and every page hides what is off."""
    return jsonify(site.public()), 200


@bp.route('/site/logo', methods=['GET'])
def get_logo():
    """Public, like the name: the login page shows the laboratory's logo."""
    path, kind = site.logo_file()
    if not path:
        return jsonify({'message': 'This installation has no logo.'}), 404
    response = send_file(path, mimetype=site.LOGO_TYPES[kind], max_age=3600)
    # What was stored was checked (services/site.py); this is the second
    # lock: opened on its own, the file may run nothing, load nothing and is
    # not to be taken for anything but the image type it is sent as.
    response.headers['Content-Security-Policy'] = "default-src 'none'; style-src 'unsafe-inline'; sandbox"
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response


@bp.route('/site/logo', methods=['PUT'])
@jwt_required_custom
@installation_admin_required
def set_logo():
    """The image itself as the body, or a form upload under "file"."""
    # Refused by its announced length before it is read, and never read past
    # the limit: an upload here is small by definition.
    limit = site.LOGO_MAX_BYTES
    if request.content_length is not None and request.content_length > limit + 64 * 1024:
        raise site.SiteError(f'The logo is at most {limit // 1024} kB.')
    upload = request.files.get('file') if request.files else None
    data = upload.stream.read(limit + 1) if upload is not None else request.stream.read(limit + 1)
    site.save_logo(data)
    return jsonify(site.describe()), 200


@bp.route('/site/logo', methods=['DELETE'])
@jwt_required_custom
@installation_admin_required
def delete_logo():
    site.delete_logo()
    return jsonify(site.describe()), 200


@bp.route('/site/settings', methods=['GET'])
@jwt_required_custom
@installation_admin_required
def get_settings():
    return jsonify(site.describe()), 200


@bp.route('/site/settings', methods=['PUT'])
@jwt_required_custom
@installation_admin_required
def set_settings():
    site.save(request.get_json(silent=True))
    return jsonify(site.describe()), 200


@bp.route('/site/template', methods=['POST'])
@jwt_required_custom
@installation_admin_required
def save_template():
    """Make the running experiment's settings what a new experiment starts with."""
    files = site.save_template()
    return jsonify({'template': files}), 200


@bp.route('/site/template', methods=['DELETE'])
@jwt_required_custom
@installation_admin_required
def clear_template():
    site.clear_template()
    return jsonify({'template': []}), 200


# ── Plug-ins: a laboratory's own instruments (app/hardware) ──────────────────
# A plug-in is code the server runs with its own rights, so installing one is
# for the administrators of the installation alone, never for an API token
# (this blueprint is closed to tokens), and every change is in the audit trail.

PLUGIN_WARNING = ('A plug-in is a program. It runs inside the DAQ server with all of the '
                  "server's rights: it can read and change every file the server can. Install "
                  'only files you wrote or trust.')


def _plugin_listing():
    """Every kind: where the files go, which are there, and what became of each."""
    import os
    from ..core import plugins
    found = {kind: [(info.source, info.key, info.label, info.available, info.error) for info in listing()]
             for kind, (listing, _) in _registries().items()}
    kinds = {}
    for kind, what in plugins.KINDS.items():
        files = []
        for path in plugins.plugin_files(kind):
            mine = [entry for entry in found[kind] if entry[0] == path]
            try:
                size, modified = os.path.getsize(path), os.path.getmtime(path)
            except OSError:
                size, modified = 0, 0
            files.append({
                'name': os.path.basename(path), 'size': size, 'modified': modified,
                # Something of it can be used. Neither loaded nor an error:
                # installed since the server last looked.
                'loaded': any(ok for *_, ok, _ in mine),
                'provides': [{'key': key, 'label': label} for _, key, label, ok, _ in mine if ok],
                'errors': [error for _, _, _, ok, error in mine if not ok and error],
            })
        kinds[kind] = {'what': what, 'directory': plugins.plugins_dir(kind), 'files': files}
    return {'kinds': kinds, 'warning': PLUGIN_WARNING}


def _registries():
    """kind -> (its listing, load_new_files)."""
    from ..boards.drivers import registry as daq_registry
    from ..readers.current import registry as current_registry
    from ..readers.slow_control import registry as slow_control_registry
    return {'current': (current_registry.modules, current_registry.load_new_files),
            'daq': (daq_registry.drivers, daq_registry.load_new_files),
            'slow_control': (slow_control_registry.listing, slow_control_registry.load_new_files)}


def _plugin_error(error):
    return jsonify({'message': str(error)}), 400


@bp.route('/site/plugins', methods=['GET'])
@jwt_required_custom
@installation_admin_required
def list_plugins():
    return jsonify(_plugin_listing()), 200


@bp.route('/site/plugins/<kind>', methods=['POST'])
@jwt_required_custom
@installation_admin_required
def install_plugin(kind):
    """Install a plug-in file: a form upload under "file" (and "replace" = 1
    to overwrite one of the same name). A new file is loaded at once; one that
    replaces a loaded file takes effect when the server is restarted."""
    from ..core import plugins
    upload = request.files.get('file') if request.files else None
    if upload is None:
        return jsonify({'message': 'Choose the plug-in file to install.'}), 400
    if request.content_length is not None and request.content_length > plugins.MAX_PLUGIN_BYTES + 64 * 1024:
        return jsonify({'message': 'The file is larger than 1 MB: a plug-in is one source file.'}), 400
    data = upload.stream.read(plugins.MAX_PLUGIN_BYTES + 1)
    replace = str(request.form.get('replace', '')).strip().lower() in ('1', 'true', 'yes', 'on')
    try:
        installed = plugins.install_file(kind, upload.filename, data, replace=replace)
    except plugins.PluginFileError as e:
        return _plugin_error(e)
    if not installed['replaced']:
        _registries()[kind][1]()
    listing = _plugin_listing()
    entry = next((f for f in listing['kinds'][kind]['files'] if f['name'] == installed['name']), None)
    listing['installed'] = {
        'name': installed['name'], 'replaced': installed['replaced'],
        'restart_needed': bool(installed['replaced']),
        'provides': entry['provides'] if entry else [],
        'errors': entry['errors'] if entry else [],
    }
    return jsonify(listing), 200


@bp.route('/site/plugins/<kind>/<name>', methods=['DELETE'])
@jwt_required_custom
@installation_admin_required
def remove_plugin(kind, name):
    """Delete a plug-in file. What it provided stays loaded, and usable,
    until the server is restarted."""
    from ..core import plugins
    try:
        plugins.remove_file(kind, name)
    except plugins.PluginFileError as e:
        return _plugin_error(e)
    return jsonify(_plugin_listing()), 200
