"""What belongs to one PC and one person: phone-settings.json, next to this file. The README explains the fields.

phone-settings.example.json stands in while there is no file of your own. Its addresses fit no real machine.
PHONE_SETTINGS can name another file; the tests use that.
"""
import base64
import json
import os
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
CHAT = Path.home() / 'agent-channel'      # where the shared chat keeps its files


def load():
    path = Path(os.environ.get('PHONE_SETTINGS') or HERE / 'phone-settings.json')
    if not path.exists():
        print(f'{path.name} is missing. Copy phone-settings.example.json and fill it in.', file=sys.stderr)
        path = HERE / 'phone-settings.example.json'
    return json.loads(path.read_text(encoding='utf-8'))


SETTINGS = load()


def sign_in(port):
    """The header that a service on this PC wants to see. Without the file it is in, the request goes out as it is, and may be refused.
    OpenCode, port 4096: its password, unless opencode_password is false. The shared chat, port 4100: the token that its app asks for."""
    token = CHAT / 'ui.token'
    if port == 4100 and token.exists(): return {'X-UI-Token': token.read_text(encoding='utf-8').strip()}
    secret = HERE / '.opencode-server-password'
    if port != 4096 or not SETTINGS.get('opencode_password', True) or not secret.exists(): return {}
    return {'Authorization': 'Basic ' + base64.b64encode(f"opencode:{secret.read_text(encoding='utf-8').strip()}".encode()).decode()}


def for_page():
    """The addresses that the page links to. Nothing else of the settings leaves this PC."""
    return {'desktop': 'https://' + SETTINGS['desktop']['host'], 'laptop': 'https://' + SETTINGS['laptop']['host'], 'timeZone': SETTINGS['time_zone']}
