#!/usr/bin/env python3

from __future__ import annotations

import copy
import logging
import socket

from datetime import datetime
from functools import cached_property
from typing import Any
from urllib.parse import urlsplit

import orjson

from redis import Redis, ConnectionPool
from redis.connection import UnixDomainSocketConnection

from lacuscore import LacusCore, LacusCoreMonitoring
from playwrightcapture import get_devices, PlaywrightDevice

from .default import get_config, get_socket_path, get_homedir
from .default.exceptions import ConfigError


class Lacus():

    def __init__(self) -> None:
        self.logger = logging.getLogger(f'{self.__class__.__name__}')
        self.logger.setLevel(get_config('generic', 'loglevel'))

        self.redis_pool: ConnectionPool = ConnectionPool(
            connection_class=UnixDomainSocketConnection,
            path=get_socket_path('cache'),
            health_check_interval=10)

        self.redis_pool_decoded: ConnectionPool = ConnectionPool(
            connection_class=UnixDomainSocketConnection,
            path=get_socket_path('cache'),
            decode_responses=True,
            health_check_interval=10)

        self.interactive_allowed = get_config('generic', 'allow_interactive', quiet=True)
        self.headed_allowed = get_config('generic', 'allow_headed')

        if remote_headed_settings := get_config('generic', 'remote_headed_settings'):
            self.remote_headed_allowed = remote_headed_settings.get('allow_remote_headed', False)
            self.remote_headed_backend_type = remote_headed_settings.get('backend_type')
            self.public_base_url = remote_headed_settings.get('public_base_url')
        else:
            self.remote_headed_allowed = False
            self.remote_headed_backend_type = None
            self.public_base_url = ''

        if tt_settings := get_config('generic', 'trusted_timestamp_settings'):
            self.tt_default_enabled = tt_settings.get('enable_default', False)
        else:
            self.tt_default_enabled = False

        self.core = LacusCore(self.redis, tor_proxy=get_config('generic', 'tor_proxy'),
                              i2p_proxy=get_config('generic', 'i2p_proxy'),
                              only_global_lookups=get_config('generic', 'only_global_lookups'),
                              loglevel=get_config('generic', 'loglevel'),
                              max_capture_time=get_config('generic', 'max_capture_time'),
                              expire_results=get_config('generic', 'expire_results'),
                              max_retries=get_config('generic', 'max_retries'),
                              tt_settings=get_config('generic', 'trusted_timestamp_settings'),
                              headed_allowed=self.headed_allowed,
                              remote_headed_allowed=self.remote_headed_allowed,
                              remote_headed_backend_type=self.remote_headed_backend_type
                              )

        self.monitoring = LacusCoreMonitoring(self.redis_decode)

        self.global_proxy = {}
        if global_proxy := get_config('generic', 'global_proxy'):
            if global_proxy.get('enable'):
                if not global_proxy.get('server'):
                    raise ConfigError(f'Invalid config for global proxy: {global_proxy}')
                self.global_proxy = copy.copy(global_proxy)
                self.global_proxy.pop('enable')

        self._proxies_path = get_homedir() / 'config' / 'proxies.json'
        self._proxies: dict[str, Any] = {}
        self._proxies_last_change: float = 0

    @property
    def redis(self) -> Redis:  # type: ignore[type-arg]
        return Redis(connection_pool=self.redis_pool)

    @property
    def redis_decode(self) -> Redis:  # type: ignore[type-arg]
        return Redis(connection_pool=self.redis_pool_decoded)

    def check_redis_up(self) -> bool:
        return self.redis.ping()

    def redis_status(self) -> dict[str, Any]:
        redis_info = self.redis.info()
        return {'total_keys': redis_info['db0']['keys'] if 'db0' in redis_info else 0,
                'current_memory_use': redis_info['used_memory_rss_human'],
                'peak_memory_use': redis_info['used_memory_peak_human']}

    def make_remote_headed_base_url(self, capture_uuid: str) -> str:
        return f'{self.public_base_url}/interactive/{capture_uuid}/view'

    @property
    def is_busy(self) -> bool:
        max_concurrent_captures = get_config('generic', 'concurrent_captures')
        number_ongoing_captures = len(self.monitoring.get_ongoing_captures())
        if max_concurrent_captures <= number_ongoing_captures:
            return True
        # If the ongoing capture list is not full, we need to check if the queue is also very long
        enqueued_captures = len(self.monitoring.get_enqueued_captures())
        return number_ongoing_captures + enqueued_captures >= max_concurrent_captures

    def status(self) -> dict[str, Any]:
        to_return: dict[str, Any] = {}
        to_return['max_concurrent_captures'] = get_config('generic', 'concurrent_captures')
        to_return['max_capture_time'] = get_config('generic', 'max_capture_time')
        ongoing_captures = self.monitoring.get_ongoing_captures()
        to_return['ongoing_captures'] = len(ongoing_captures)
        to_return['captures_time'] = {uuid: (datetime.now() - start_time).total_seconds() for uuid, start_time in ongoing_captures}
        enqueued_captures = self.monitoring.get_enqueued_captures()
        to_return['enqueued_captures'] = len(enqueued_captures)
        return to_return

    def get_proxy_settings(self, name: str | dict[str, str]) -> dict[str, Any]:
        """
        Get a proxy from the configuration.
        """
        if isinstance(name, dict):
            name = name.get('server', '')
        if not name:
            self.logger.warning(f'No proxy name provided, cannot get the settings: {name}')
            return {}
        proxies = self.get_proxies()
        if name in proxies:
            return proxies[name]
        return {}

    def _check_proxies_ports_open(self, proxies: dict[str, Any]) -> dict[str, Any]:
        """
        Just make sure all the IPs/ports of all the proxies are reachable
        """
        to_return = {}
        for name, settings in proxies.items():
            if 'proxy_url' not in settings:
                # broken proxy settings
                self.logger.warning(f'The proxy config for {name} has no server key: {settings}')
                continue
            splitted_proxy_url = urlsplit(settings['proxy_url'])
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.settimeout(1)
                if s.connect_ex((splitted_proxy_url.hostname, splitted_proxy_url.port)) == 0:
                    to_return[name] = settings
                else:
                    self.logger.warning(f'The proxy config for {name} is unreachable: {settings["proxy_url"]}')
        return to_return

    def get_proxies(self) -> dict[str, Any]:
        """
        Get the pre-configured proxies from the configuration.
        """
        if not self._proxies_path.exists():
            self.logger.info('No proxies configured.')
            return {}
        if self._proxies_path.stat().st_mtime != self._proxies_last_change:
            self._proxies_last_change = self._proxies_path.stat().st_mtime
            try:
                with self._proxies_path.open('rb') as f:
                    self._proxies = self._check_proxies_ports_open(orjson.loads(f.read()))
            except orjson.JSONDecodeError:
                self.logger.warning('Proxies file is not valid JSON.')
                self._proxies = {}
            except Exception as e:
                self.logger.warning(f'Error loading proxies file: {e}')
                self._proxies = {}
        return self._proxies

    @cached_property
    def get_playwright_devices(self) -> dict[str, dict[str, dict[str, PlaywrightDevice]]]:
        """The pre-configured devices provided by playwright"""
        return get_devices()

    @cached_property
    def get_settings(self) -> dict[str, str | bool | int]:
        """The public settings for the instance"""
        return {
            "interactive_allowed": self.interactive_allowed,
            "headed_allowed": self.headed_allowed,
            "remote_headed_allowed": self.remote_headed_allowed,
            "trusted_timestamps_default": self.tt_default_enabled,
            "i2p_enabled": bool(get_config('generic', 'i2p_proxy')),
            "tor_enabled": bool(get_config('generic', 'tor_proxy')),
        }
