#!/usr/bin/env python3

from __future__ import annotations

import os
import socket
from contextlib import closing
from functools import lru_cache
from http import HTTPStatus
from http.client import HTTPConnection, HTTPException, HTTPResponse
from pathlib import Path

from flask import Request

from lacus.default import get_homedir


VIEWER_PROBE_TIMEOUT = 2.0


def check_tactus_http(listen_ip: str | None, listen_port: int | str | None) -> bool:
    if listen_port is None:
        return False
    host = {'0.0.0.0': '127.0.0.1', '::': '::1'}.get(listen_ip or '', listen_ip or '127.0.0.1')
    try:
        with closing(HTTPConnection(host, int(listen_port), timeout=VIEWER_PROBE_TIMEOUT)) as connection:
            connection.request('HEAD', '/interactive/assets/wrapper.css')
            with connection.getresponse() as response:
                return response.status == HTTPStatus.OK
    except (HTTPException, OSError, ValueError):
        return False


def check_xpra_http(socket_path: str) -> bool:
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(VIEWER_PROBE_TIMEOUT)
            connection.connect(socket_path)
            connection.sendall(b'HEAD / HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n')
            with HTTPResponse(connection, method='HEAD') as response:
                response.begin()
                return response.status == HTTPStatus.OK
    except (HTTPException, OSError, ValueError):
        return False


def src_request_ip(request: Request) -> str | None:
    # NOTE: X-Real-IP is the IP passed by the reverse proxy in the headers.
    real_ip = request.headers.get('X-Real-IP')
    if not real_ip:
        real_ip = request.remote_addr
    return real_ip


@lru_cache(64)
def get_secret_key() -> bytes:
    secret_file_path: Path = get_homedir() / 'secret_key'
    if not secret_file_path.exists() or secret_file_path.stat().st_size < 64:
        if not secret_file_path.exists() or secret_file_path.stat().st_size < 64:
            with secret_file_path.open('wb') as f:
                f.write(os.urandom(64))
    with secret_file_path.open('rb') as f:
        return f.read()
