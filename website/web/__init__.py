#!/usr/bin/env python3

from __future__ import annotations

import datetime
import logging
import logging.config
import os

from collections import defaultdict
from importlib.metadata import version
from typing import Any

from flask import Flask, request, send_from_directory
from flask_restx import Api, Resource, fields  # type: ignore[import-untyped]
from redis.exceptions import RedisError

from lookyloo_models import CaptureSettingsError
from lacuscore import CaptureStatus, CaptureResponse
from lacuscore.helpers import SessionStatus, SessionMetadata

from lacus.default import get_config
from lacus.lacus import Lacus

from werkzeug.routing import BaseConverter

from .helpers import check_tactus_http, check_xpra_http, get_secret_key
from .proxied import ReverseProxied

logging.config.dictConfig(get_config('logging'))

logger = logging.getLogger(__name__)

app: Flask = Flask(__name__)

app.wsgi_app = ReverseProxied(app.wsgi_app)  # type: ignore[method-assign]

app.config['SECRET_KEY'] = get_secret_key()


# Make sure the UUIDs are UUIDs, but keep them as string
class UUIDConverter(BaseConverter):
    regex = (
        r"[A-Fa-f0-9]{8}-[A-Fa-f0-9]{4}-"
        r"[A-Fa-f0-9]{4}-[A-Fa-f0-9]{4}-[A-Fa-f0-9]{12}"
    )


app.url_map.converters['uuid'] = UUIDConverter

api = Api(app, title='Lacus API',
          description='API to query lacus.',
          version=version('lacus'))

lacus: Lacus = Lacus()


@app.route('/favicon.ico')
def favicon() -> Any:
    return send_from_directory(os.path.join(app.root_path, 'static'),
                               'favicon.ico', mimetype='image/vnd.microsoft.icon')


@api.errorhandler(CaptureSettingsError)  # type: ignore[untyped-decorator]
def handle_pydandic_validation_exception(error: CaptureSettingsError) -> tuple[dict[str, Any], int]:
    '''Return the validation error message and 400 status code'''
    if error.pydantic_validation_errors:
        logger.warning(f'Unable to validate capture settings: {error.pydantic_validation_errors}')
        return {'error': 'Unable to validate capture settings.',
                'details': error.pydantic_validation_errors.errors()}, 400
    logger.warning(f'Unable to validate capture settings: {error}')
    return {'error': str(error)}, 400


@api.route('/redis_up')
@api.doc(description='Check if redis is up and running')
class RedisUp(Resource):  # type: ignore[misc]

    def get(self) -> bool:
        return lacus.check_redis_up()


http_creds_model = api.model('HttpCredentialModel', {
    'username': fields.String(example='admin'),
    'password': fields.String(example='password')
})

viewport_model = api.model('ViewportModel', {
    'width': fields.Integer(example=1024),
    'height': fields.Integer(example=768)
})

geolocation_model = api.model('GeolocalisationModel', {
    'longitude': fields.Float(example=12.453389),
    'latitude': fields.Float(example=41.902916)
})

max_retries = get_config('generic', 'max_retries')

submit_fields_post = api.model('SubmitFieldsPost', {
    'url': fields.Url(description="The URL to capture", example=''),
    'document': fields.String(description="A base64 encoded document, it can be anything a browser can display.", example=''),
    'document_name': fields.String(description="The name of the document.", example=''),
    'depth': fields.Integer(description="Depth of the capture, based on te URLs that can be found in the rendered page.", example=0),
    'rendered_hostname_only': fields.Boolean(description="If depth is >0, which URLs are we capturing (only the ones with the same hostname as the rendered page, or all of them.)", example=True),
    'browser': fields.String(description="Use this browser. Must be chromium, firefox or webkit.", example='webkit'),
    'device_name': fields.String(description="Use the pre-configured settings for this device. Get a list from /json/devices.", example='Nexus 6'),
    'user_agent': fields.String(description="User agent to use for the capture", example='Mozilla/5.0 (X11; Ubuntu; Linux x86_64; rv:109.0) Gecko/20100101 Firefox/116.0'),
    'proxy': fields.Url(description="Proxy to use for the capture. Format: [scheme]://[username]:[password]@[hostname]:[port]", example=''),
    'socks5_dns_resolver': fields.String(description="DNS server to use when resolving IPs through a Socks5 proxy only", example='1.1.1.1'),
    'general_timeout_in_sec': fields.Integer(description="General timeout for the capture. It will be killed regardless the status after that time.", example=300),
    'cookies': fields.String(description="JSON export of a list of cookies as exported from an other capture", example=''),
    'storage': fields.String(description="JSON export of a storage state as exported from an other capture", example=''),
    'headers': fields.String(description="Headers to pass to the capture", example='Accept-Language: en-US;q=0.5, fr-FR;q=0.4'),
    'http_credentials': fields.Nested(http_creds_model, description="HTTP Authentication settings"),
    'geolocation': fields.Nested(geolocation_model, description="The geolocalisation of the browser"),
    'viewport': fields.Nested(viewport_model, description="The viewport of the capture"),
    'timezone_id': fields.String(description="The timezone ID of the browser", example='Europe/Paris'),
    'locale': fields.String(description="The locale of the browser", example='en-US'),
    'color_scheme': fields.String(description="The color scheme of the browser", example='dark'),
    'java_script_enabled': fields.Boolean(description="If False, javascript won't be executed when rendering the page", example=True),
    'referer': fields.String(description="Referer to pass to the capture", example='https://circl.lu'),
    'with_screenshot': fields.Boolean(description="If False, PlaywrightCapture won't take a screenshot of the rendered URL", example=True),
    'with_favicon': fields.Boolean(description="Attempts to get favicons related to the landing page of the capture", example=False),
    'with_video': fields.Boolean(description="Generate a video of the capture.", example=False),
    'with_trusted_timestamps': fields.Boolean(description="(if configured) Triggers requests to get Trusted Timestamps (RFC 3161) for HAR, Screenshot, rendered HTML.", example=False),
    'allow_tracking': fields.Boolean(description="Attempt to let the website violate your privacy", example=False),
    'headless': fields.Boolean(description="If false, run the browser in headed mode. Requires a graphical environment", example=True),
    'init_script': fields.String(description="A JavaScript to execute on each captured page", example="console.log('This is a test');"),
    'max_retries': fields.Integer(description=f"The maximum anount of retries for this capture (any value higher than {max_retries} will be ignored).", example=max_retries),
    'remote_headfull': fields.Boolean(description="If true, enqueue a headed remote capture session.", example=False),
    'force': fields.Boolean(description="Force a capture, even if the same one was already done recently", example=False),
    'recapture_interval': fields.Integer(description="The minimal interval to re-trigger a capture, unless force is True", example=300),
    'final_wait': fields.Integer(description="The very last wait time, after the instrumentation is done.", example=5),
    'priority': fields.Integer(description="Priority of the capture, the highest, the better", example=-5),
})


@api.route('/enqueue')
class Enqueue(Resource):  # type: ignore[misc]

    @api.doc(body=submit_fields_post)  # type: ignore[untyped-decorator]
    @api.produces(['text/text'])  # type: ignore[untyped-decorator]
    def post(self) -> str:
        to_query: dict[str, Any] = request.get_json(force=True)
        if to_query.get('remote_headfull') and not lacus.remote_headed_allowed:
            api.abort(403, 'Remote headfull captures are disabled by configuration.')
        if proxy := to_query.get('proxy'):
            if proxy_settings := lacus.get_proxy_settings(proxy):
                to_query['proxy'] = proxy_settings['proxy_url']
                if dns_resolver := proxy_settings.get('dns_resolver'):
                    to_query['socks5_dns_resolver'] = dns_resolver
        perma_uuid = lacus.core.enqueue(
            url=to_query.get('url'),
            document_name=to_query.get('document_name'),
            document=to_query.get('document'),
            depth=to_query.get('depth', 0),
            browser=to_query.get('browser'),
            device_name=to_query.get('device_name'),
            user_agent=to_query.get('user_agent'),
            proxy=lacus.global_proxy if lacus.global_proxy else to_query.get('proxy'),
            socks5_dns_resolver=to_query.get('socks5_dns_resolver'),
            general_timeout_in_sec=to_query.get('general_timeout_in_sec'),
            cookies=to_query.get('cookies'),
            storage=to_query.get('storage'),
            headers=to_query.get('headers'),
            http_credentials=to_query.get('http_credentials'),
            viewport=to_query.get('viewport'),
            geolocation=to_query.get('geolocation'),
            timezone_id=to_query.get('timezone_id'),
            locale=to_query.get('locale'),
            color_scheme=to_query.get('color_scheme'),
            java_script_enabled=to_query.get('java_script_enabled', True),
            referer=to_query.get('referer'),
            with_screenshot=to_query.get('with_screenshot', True),
            with_favicon=to_query.get('with_favicon', False),
            with_video=to_query.get('with_video', False),
            with_trusted_timestamps=to_query.get('with_trusted_timestamps', lacus.tt_default_enabled),
            allow_tracking=to_query.get('allow_tracking', False),
            headless=to_query.get('headless', True),
            init_script=to_query.get('init_script'),
            max_retries=to_query.get('max_retries'),
            rendered_hostname_only=to_query.get('rendered_hostname_only', True),
            remote_headfull=to_query.get('remote_headfull', False),
            force=to_query.get('force', False),
            recapture_interval=to_query.get('recapture_interval', 300),
            final_wait=to_query.get('final_wait', 5),
            priority=to_query.get('priority', 0),
            uuid=to_query.get('uuid', None)
        )
        return perma_uuid


@api.route('/capture_status/<uuid:capture_uuid>')
@api.doc(description='Get the status of a capture.',
         params={'capture_uuid': 'The UUID of the capture'})
class CaptureStatusQuery(Resource):  # type: ignore[misc]

    def get(self, capture_uuid: str) -> CaptureStatus:
        return lacus.core.get_capture_status(capture_uuid)


@api.route('/capture_result/<uuid:capture_uuid>')
@api.doc(description='Get the result of a capture.',
         params={'capture_uuid': 'The UUID of the capture'})
class CaptureResult(Resource):  # type: ignore[misc]

    def get(self, capture_uuid: str) -> CaptureResponse:
        return lacus.core.get_capture(capture_uuid)


remote_headed_status_model = api.model('SessionStatusModel', {
    'uuid': fields.String(description='Capture UUID associated with the remote headed session'),
    'status': fields.String(description='High-level remote headed session status (unknown, starting, ready, error, stopped, expired).'),
    'raw_status': fields.Integer(description='Numeric SessionStatus value as stored in Redis.'),
    'finish_requested': fields.Boolean(description='Whether a final capture was requested for this session.'),
    'view_url': fields.String(description='Optional public URL to open in a browser to view the session, if configured by the deployment.'),
    'created_at': fields.Integer(description='Unix timestamp when the remote headed session was created'),
    'expires_at': fields.Integer(description='Unix timestamp when the remote headed session will expire'),
})


def _session_status_to_str(status: int) -> str:
    mapping = {
        int(SessionStatus.UNKNOWN): 'unknown',
        int(SessionStatus.STARTING): 'starting',
        int(SessionStatus.READY): 'ready',
        int(SessionStatus.ERROR): 'error',
        int(SessionStatus.STOPPED): 'stopped',
        int(SessionStatus.EXPIRED): 'expired',
    }
    return mapping.get(status, 'unknown')


@api.route('/interactive/<uuid:capture_uuid>')
@api.doc(description='Get the status and public view details for a remote headed capture session.',
         params={'capture_uuid': 'The UUID of the remote headfull capture'})
class RemoteHeadedSession(Resource):  # type: ignore[misc]

    @api.marshal_with(remote_headed_status_model, skip_none=True)  # type: ignore[untyped-decorator]
    def get(self, capture_uuid: str) -> dict[str, Any]:
        if not lacus.remote_headed_allowed:
            api.abort(403, 'Remote headfull captures are disabled by configuration.')
        meta: SessionMetadata | None = lacus.core.get_session_metadata(capture_uuid)
        if not meta:
            api.abort(404, f'No remote headead session metadata for capture UUID {capture_uuid}.')
            return {}  # unreachable; satisfies mypy after api.abort()

        status_int = int(meta.get('status', int(SessionStatus.UNKNOWN)))
        return {
            'uuid': capture_uuid,
            'status': _session_status_to_str(status_int),
            'raw_status': status_int,
            'finish_requested': bool(meta.get('finish_requested')),
            'view_url': lacus.make_remote_headed_base_url(capture_uuid),
            'created_at': meta.get('created_at'),
            'expires_at': meta.get('expires_at'),
        }


interactive_health_model = api.model('InteractiveHealth', {
    'tactus': fields.String(description='HTTP reachability of the configured Tactus listener.',
                            enum=['available', 'unavailable']),
    'xpra': fields.String(description='HTTP reachability of the capture’s Xpra socket, when a capture UUID is supplied.',
                         enum=['available', 'unavailable', 'inactive', 'unknown']),
    'session_status': fields.String(description='Stored session status, when a capture UUID is supplied.'),
    'message': fields.String(description='Details about a failed check.'),
})


@api.route('/interactive/health', '/interactive/<uuid:capture_uuid>/health')
@api.doc(description='Check Tactus HTTP reachability and, with a capture UUID, the capture’s Xpra socket.')
class InteractiveHealth(Resource):  # type: ignore[misc]

    @api.response(200, 'The requested components are reachable.', interactive_health_model)  # type: ignore[untyped-decorator]
    @api.response(403, 'Interactive captures are disabled.')  # type: ignore[untyped-decorator]
    @api.response(404, 'No interactive session metadata exists for the supplied UUID.')  # type: ignore[untyped-decorator]
    @api.response(409, 'The requested session is inactive.', interactive_health_model)  # type: ignore[untyped-decorator]
    @api.response(503, 'A requested component or the session metadata is unavailable.', interactive_health_model)  # type: ignore[untyped-decorator]
    def get(self, capture_uuid: str | None = None) -> tuple[dict[str, str], int]:
        if not lacus.remote_headed_allowed:
            return {'message': 'Remote headfull captures are disabled by configuration.'}, 403

        settings = get_config('generic', 'remote_headed_settings')
        tactus_up = check_tactus_http(settings.get('tactus_listen_ip'), settings.get('tactus_listen_port'))
        health = {'tactus': 'available' if tactus_up else 'unavailable'}
        if capture_uuid is None:
            return health, 200 if tactus_up else 503

        capture_uuid = capture_uuid.lower()
        try:
            metadata = lacus.core.get_session_metadata(capture_uuid)
            if not metadata:
                return {'message': f'No remote headed session metadata for capture UUID {capture_uuid}.'}, 404

            status = int(metadata.get('status', SessionStatus.UNKNOWN))
            health['session_status'] = _session_status_to_str(status)
            if status != SessionStatus.READY:
                health['xpra'] = 'inactive'
                return health, 409

            backend_metadata = lacus.core.get_session_backend_metadata(capture_uuid)
        except RedisError:
            health['xpra'] = 'unknown'
            health['message'] = 'Unable to retrieve interactive session metadata.'
            return health, 503

        socket_path = (backend_metadata or {}).get('socket_path')
        xpra_up = bool(socket_path and check_xpra_http(socket_path))
        health['xpra'] = 'available' if xpra_up else 'unavailable'
        return health, 200 if tactus_up and xpra_up else 503


@api.route('/interactive/<uuid:capture_uuid>/finish')
@api.doc(description='Request a final capture of the current page for a remote headed session.',
         params={'capture_uuid': 'The UUID of the remote headfull capture'})
class RemoteHeadedFinish(Resource):  # type: ignore[misc]

    def post(self, capture_uuid: str) -> tuple[dict[str, Any], int]:
        if not lacus.remote_headed_allowed:
            return {'error': 'Remote headfull captures are disabled by configuration.'}, 403
        if not lacus.core.request_finish(capture_uuid):
            return {'error': f'No remote headed session metadata for capture UUID {capture_uuid}.'}, 404

        if meta := lacus.core.get_session_metadata(capture_uuid):
            status_int = int(meta.get('status', int(SessionStatus.UNKNOWN)))
            if status_int in (int(SessionStatus.STOPPED), int(SessionStatus.EXPIRED), int(SessionStatus.ERROR)):
                return {
                    'error': 'Remote headed session is not active; cannot request capture.',
                    'status': _session_status_to_str(status_int),
                    'raw_status': status_int,
                }, 409

            return {
                'uuid': capture_uuid,
                'status': _session_status_to_str(status_int),
                'raw_status': status_int,
                'finish_requested': True,
            }, 202

        status_int = int(SessionStatus.UNKNOWN)
        return {
            'error': 'Session unknown',
            'status': _session_status_to_str(status_int),
            'raw_status': status_int,
        }, 409


stats_model = api.model('StatsModel', {
    'captures': fields.Integer,
    'retry_success': fields.Integer,
    'retry_failed': fields.Integer,
    'errors': fields.List(fields.List(fields.String)),
})


@api.route('/daily_stats')
@api.route('/daily_stats/<string:date>')
@api.doc(description='Get the statistics for a day.',
         params={'date': 'The date in ISO format YYYY-MM-DD'})
class DailyStats(Resource):  # type: ignore[misc]

    @api.marshal_with(stats_model, skip_none=True)  # type: ignore[untyped-decorator]
    def get(self, date: str | None=None) -> dict[str, Any]:
        if 'date' in request.args:
            date = request.args['date']
        if not date:
            date = datetime.date.today().isoformat()
        return lacus.monitoring.get_stats(date, cardinality_only=True)


stats_details_model = api.model('StatsDetailsModel', {
    'captures': fields.List(fields.String),
    'retry_success': fields.List(fields.String),
    'retry_failed': fields.List(fields.String),
    'errors': fields.List(fields.List(fields.String)),
})


@api.route('/daily_stats_details')
@api.route('/daily_stats_details/<string:date>')
@api.doc(description='Get the statistics for a day, with lists of successful/failed URLs.',
         params={'date': 'The date in ISO format YYYY-MM-DD'})
class DailyStatsDetails(Resource):  # type: ignore[misc]

    @api.marshal_with(stats_details_model, skip_none=True)  # type: ignore[untyped-decorator]
    def get(self, date: str | None=None) -> dict[str, Any]:
        if 'date' in request.args:
            date = request.args['date']
        if not date:
            date = datetime.date.today().isoformat()
        return lacus.monitoring.get_stats(date, cardinality_only=False)


@api.route('/db_status')
@api.doc(description='Get a few infos about Redis usage.')
class DBSatus(Resource):  # type: ignore[misc]

    def get(self) -> dict[str, Any]:
        return lacus.redis_status()


@api.route('/ongoing_captures')
@api.route('/ongoing_captures/<int:with_settings>')
@api.doc(description='Get all the ongoing captures.',
         params={'with_settings': 'If set, returns the settings.'})
class OngoingCaptures(Resource):  # type: ignore[misc]

    def get(self, with_settings: int | None=None) -> list[tuple[str, str]] | dict[str, Any]:
        ongoing = lacus.monitoring.get_ongoing_captures()
        _ongoing = [(uuid, d.isoformat()) for uuid, d in ongoing]
        if 'with_settings' in request.args:
            with_settings = True
        if not with_settings:
            return _ongoing
        to_return: dict[str, dict[str, dict[str, Any] | str]] = defaultdict(dict)
        for uuid, capture_time in _ongoing:
            to_return[uuid]['settings'] = lacus.monitoring.get_capture_settings(uuid)
            to_return[uuid]['capture_time'] = capture_time
        return to_return


@api.route('/enqueued_captures')
@api.route('/enqueued_captures/<int:with_settings>')
@api.doc(description='Get all the enqueued but not yet ongoing captures.',
         params={'with_settings': 'If set, returns the settings.'})
class EnqueuedCaptures(Resource):  # type: ignore[misc]

    def get(self, with_settings: int | None=None) -> list[tuple[str, float]] | dict[str, Any]:
        enqueued = lacus.monitoring.get_enqueued_captures()
        if 'with_settings' in request.args:
            with_settings = True
        if not with_settings:
            return enqueued
        to_return: dict[str, dict[str, dict[str, Any] | str | float]] = defaultdict(dict)
        for uuid, priority in enqueued:
            to_return[uuid]['settings'] = lacus.monitoring.get_capture_settings(uuid)
            to_return[uuid]['priority'] = priority
        return to_return


@api.route('/lacus_status')
@api.doc(description='Get the status of the Lacus instance.')
class LacusStatus(Resource):  # type: ignore[misc]

    def get(self) -> dict[str, Any]:
        return lacus.status()


@api.route('/playwright_devices')
@api.doc(description='Get the browsers settings for the devices known my the Playwright version in use.')
class PlaywrightDevices(Resource):  # type: ignore[misc]

    def get(self) -> dict[str, Any]:
        return lacus.get_playwright_devices


@api.route('/settings')
@api.doc(description='Get the public settings of the instance.')
class Settings(Resource):  # type: ignore[misc]

    def get(self) -> dict[str, Any]:
        return lacus.get_settings


@api.route('/proxies')
@api.doc(description='Get the list of pre-configured proxies.')
class Proxies(Resource):  # type: ignore[misc]

    def get(self) -> dict[str, Any]:
        proxies = lacus.get_proxies()
        if not proxies:
            return {}
        to_return = {}
        # Only return description and details.
        for proxy_name, proxy_settings in proxies.items():
            if proxy_settings.get('stopped'):
                continue
            to_return[proxy_name] = {
                'description': proxy_settings['description'],
                'meta': proxy_settings['meta']
            }
        return to_return


@api.route('/is_busy')
@api.doc(description='Check if Lacus is busy (ongoing captures >= max ongoing captures).')
class LacusIsBusy(Resource):  # type: ignore[misc]

    def get(self) -> bool:
        return lacus.is_busy
