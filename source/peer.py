"""Minimal loopback HTTP client used for desk-to-desk calls."""
import http.client
import json
from urllib.parse import urlsplit


class PeerUnavailable(Exception):
    """The other desk could not be reached (stopped desk or broken relay)."""


def request(peer_url, method, path, body=None, timeout=8):
    target = urlsplit(peer_url)
    connection = http.client.HTTPConnection(target.hostname, target.port, timeout=timeout)
    try:
        if body is None:
            connection.request(method, path)
        else:
            data = json.dumps(body, ensure_ascii=False).encode('utf-8')
            connection.request(method, path, data, {'Content-Type': 'application/json'})
        response = connection.getresponse()
        status = response.status
        raw = response.read()
    except (OSError, http.client.HTTPException) as exc:
        raise PeerUnavailable(str(exc)) from exc
    finally:
        connection.close()
    try:
        payload = json.loads(raw.decode('utf-8'), parse_constant=_reject_constant)
    except (ValueError, RecursionError, UnicodeError) as exc:
        raise PeerUnavailable('invalid_peer_reply') from exc
    if status == 503 and isinstance(payload, dict) and payload.get('error') == 'desk_unreachable':
        raise PeerUnavailable('desk_unreachable')
    return status, payload


def _reject_constant(value):
    raise ValueError(value)
