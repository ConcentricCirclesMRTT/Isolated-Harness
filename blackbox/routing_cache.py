"""Short-lived, per-gateway cache of validated routing for one credential owner."""
import base64
import hashlib
import json
from time import monotonic
from route_policy import filtered_routing


def selected_account(headers):
    selected = headers.get('chatgpt-account-id')
    if selected:
        return selected
    try:
        token = headers.get('authorization', '').removeprefix('Bearer ').split('.')[1]
        claims = json.loads(base64.urlsafe_b64decode(token + '=' * (-len(token) % 4)))
        return claims.get('https://api.openai.com/auth', {}).get('chatgpt_account_id')
    except (ValueError, KeyError, IndexError, TypeError, AttributeError, UnicodeError):
        return None


class RoutingCache:
    def __init__(self, ttl=120, clock=monotonic):
        self.ttl = ttl
        self.clock = clock
        self.entries = {}

    def key(self, headers):
        account = selected_account(headers)
        authorization = headers.get('authorization', '')
        if (not isinstance(account, str) or not account or not isinstance(authorization, str)
                or not authorization.startswith('Bearer ') or not authorization[7:]):
            return None
        return account, hashlib.sha256(authorization.encode()).digest()

    def prune(self):
        now = self.clock()
        self.entries = {key: value for key, value in self.entries.items() if value[0] > now}

    def get(self, headers):
        self.prune()
        value = self.entries.get(self.key(headers))
        return value[1] if value is not None else None

    def forget(self, headers):
        self.entries.pop(self.key(headers), None)

    def remember(self, headers, payload):
        key = self.key(headers)
        if key is None:
            raise ValueError('Missing bearer workspace identity')
        # Drop names, avatars and other accounts before retaining any bytes.
        body = json.dumps(filtered_routing(payload, key[0])).encode()
        self.prune()
        if len(self.entries) >= 16:
            self.entries.pop(next(iter(self.entries)))
        self.entries[key] = self.clock() + self.ttl, body
        return body
