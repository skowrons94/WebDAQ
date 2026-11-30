# config.py
import os
from datetime import timedelta


def _session_lifetime():
    """
    Non-expiring sessions unless WEBDAQ_SESSION_HOURS says otherwise.

    A control-room browser is logged in once and left open for the length of a
    campaign; an expiry mid-run logged the operator out with no warning and,
    worse, only showed up as pages quietly going stale.

    A session is not unrevocable for that: it ends when its account is
    deactivated or removed, when its password is changed or reset (every
    session of that account, see User.session_version), or when the signing
    key is replaced (all of them). Set WEBDAQ_SESSION_HOURS where the server
    is exposed more widely than a controlled network.
    """
    raw = (os.environ.get('WEBDAQ_SESSION_HOURS') or '').strip()
    if not raw:
        return False
    try:
        hours = float(raw)
    except ValueError:
        return False
    return timedelta(hours=hours) if hours > 0 else False


class Config:
    # Both keys are left unset here on purpose: create_app() fills them from
    # the installation's own generated key (app/utils/instance.py) unless the
    # environment provides them.
    SECRET_KEY = os.environ.get('SECRET_KEY')
    JWT_SECRET_KEY = os.environ.get('JWT_SECRET_KEY')

    # The measurement directory's database: the runs.
    SQLALCHEMY_DATABASE_URI = os.environ.get('DATABASE_URL') or \
        'sqlite:///' + os.path.join(os.path.abspath(os.path.dirname(__file__)), 'app.db')
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    JWT_ACCESS_TOKEN_EXPIRES = _session_lifetime()

    # Browsers allowed to call the server from another origin, comma separated.
    # Unset allows any: the page is served from another port than the API, and
    # requests carry a bearer token rather than a cookie, so another site
    # cannot ride on a session.
    CORS_ORIGINS = [o.strip() for o in (os.environ.get('WEBDAQ_CORS_ORIGINS') or '').split(',')
                    if o.strip()] or '*'
