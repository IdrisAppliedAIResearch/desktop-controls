"""DSH web-server RPC client: launch-token exchange and unary Remote calls.

The dsh-web launcher (serve-dsh-web.ps1) publishes each server's launch token
to a shared token log. An API connection first trades the current token for a
signed operator cookie on GET /connect, then posts plain JSON envelopes to
/api; every call re-exchanges the cookie on a 401 (a DSH restart mints a new
token and operator table). dsh-phone-proxy uses the same exchange for its
browser cookie; the scheduler keeps its own API cookie in memory.
"""
import http.client
import json
import re
import uuid
from pathlib import Path

DEFAULT_HOST = '127.0.0.1'
DEFAULT_PORT = 3081
DEFAULT_TOKEN_LOG = Path.home()/'AppData'/'Local'/'Temp'/'opencode'/'dsh-web-tailnet.log'

_TOKEN = re.compile(r'token=([A-Za-z0-9_-]+)')

class DshRpcError(RuntimeError):
    """A DSH RPC failure that will not heal by retrying the same call."""

class DshRpcTransient(DshRpcError):
    """The DSH web server is unreachable or restarting; retry later."""

class DshRpc:
    def __init__(self, host=DEFAULT_HOST, port=DEFAULT_PORT, token_log=DEFAULT_TOKEN_LOG, timeout=30):
        self.host, self.port, self.timeout = host, port, timeout
        self.token_log = Path(token_log)
        self.cookie = None

    def _token(self):
        try: text = self.token_log.read_text(encoding='utf-8')
        except OSError:
            raise DshRpcTransient('The DSH launch token log is unavailable. Start DSH from the DSH card first.') from None
        found = [m.group(1) for line in text.splitlines() if (m := _TOKEN.search(line))]
        if not found:
            raise DshRpcTransient('No DSH launch token found; the DSH web server may not have printed one yet.')
        return found[-1]

    def connect(self):
        """Trade the current launch token for a signed API operator cookie."""
        token = self._token()
        conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        try:
            conn.request('GET', f'/connect?token={token}&interactions=answer')
            response = conn.getresponse(); raw = response.read()
            if response.status != 302:
                raise DshRpcError(f'DSH connect exchange returned HTTP {response.status}: {raw[:200].decode(errors="replace")}')
            cookie = next((value for name, value in response.getheaders() if name.lower() == 'set-cookie'), None)
            if not cookie: raise DshRpcError('DSH connect exchange returned no session cookie.')
            self.cookie = cookie.split(';', 1)[0]
        except DshRpcError: raise
        except OSError as exc:
            raise DshRpcTransient(f'Cannot reach the DSH web server on {self.host}:{self.port}.') from exc
        finally: conn.close()

    def rpc(self, method, args=None, timeout=None):
        """Call one Remote endpoint and return its result value."""
        payload = json.dumps({'type': 'client-request', 'rpcId': str(uuid.uuid4()),
                              'method': method, 'payload': {'args': args or {}}}).encode()
        for attempt in (0, 1):
            conn = http.client.HTTPConnection(self.host, self.port, timeout=timeout or self.timeout)
            try:
                conn.request('POST', f'/api/{method}', payload, {'Content-Type': 'application/json', 'Cookie': self.cookie or ''})
                response = conn.getresponse(); raw = response.read()
            except OSError as exc:
                raise DshRpcTransient(f'Cannot reach the DSH web server on {self.host}:{self.port}.') from exc
            finally: conn.close()
            if response.status == 401 and attempt == 0:
                self.connect(); continue
            if response.status in (502, 503, 504):
                raise DshRpcTransient(f'The DSH web server is starting or unavailable (HTTP {response.status}).')
            if response.status != 200:
                raise DshRpcError(f'DSH API returned HTTP {response.status}: {raw[:300].decode(errors="replace")}')
            try: envelope = json.loads(raw)
            except ValueError:
                raise DshRpcError('DSH API returned a non-JSON response.') from None
            result = envelope.get('result') or {}
            if result.get('ok'): return result.get('value')
            error = result.get('error') or {}
            raise DshRpcError(f"DSH {method} failed ({error.get('code', 'unknown')}): {error.get('message', '')}")
        raise AssertionError('unreachable')

    def ping(self):
        """Cheap liveness probe: read the stored Session list headers."""
        self.rpc('session/list', {'_request': {}})
