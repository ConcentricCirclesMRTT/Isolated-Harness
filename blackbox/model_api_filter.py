"""Ephemeral TLS gateway addon. Never logs credentials, prompts, or bodies."""
import json
import ctypes
import os
from pathlib import Path
from time import monotonic
import zstandard
from mitmproxy import http
from route_policy import allowed_request, allowed_payload, MODEL_HOSTS, NETWORK_HOSTS, DOC_HOSTS
from gateway import public_addresses
from desktop_egress import DesktopEgress, desktop_proxy
from routing_cache import RoutingCache, selected_account


_malloc_trim = getattr(ctypes.CDLL(None), 'malloc_trim', None)


def request_json(req):
    if req.headers.get('content-encoding', '').lower() == 'zstd':
        # The standard mitmproxy decoder caches both versions of the last body.
        # Model requests can expand to tens of megabytes and are decoded once.
        with zstandard.ZstdDecompressor().stream_reader(
            req.raw_content or b'', read_across_frames=True
        ) as decoded:
            return json.load(decoded)
    return json.loads(req.get_content(strict=True))


class ModelOnly:
    def __init__(self):
        self.current_response_ids = set()
        self.retry_after = {}
        self.http_only = False
        self.routing_cache = RoutingCache()
        proxy = desktop_proxy() if os.environ.get('BLACKBOX_DESKTOP_EGRESS') == '1' else None
        self.desktop = DesktopEgress(proxy) if proxy else None

    def remember_response(self, payload):
        if isinstance(payload, dict) and payload.get('type') in ('response.created', 'response.completed'):
            response = payload.get('response', {})
            if isinstance(response, dict) and isinstance(response.get('id'), str):
                self.current_response_ids.add(response['id'])

    def rejection(self, payload=None):
        # Only fixed schema labels; never record arbitrary strings, content or IDs.
        safe_types = {'namespace', 'function', 'custom', 'tool_search', 'web_search', 'file_search',
            'local_shell', 'shell', 'computer', 'mcp', 'image_generation'}
        if not isinstance(payload, dict): record = {'decode_error': True}
        else:
            req = payload.get('response', payload)
            if not isinstance(req, dict): req = {}
            record = {'has_response_envelope': 'response' in payload,
                'has_previous_reference': req.get('previous_response_id') is not None,
                'has_conversation_reference': any(req.get(k) is not None for k in ('conversation', 'conversation_id', 'thread_id')),
                'tool_types': [t.get('type') if t.get('type') in safe_types else 'other' for t in req.get('tools', []) if isinstance(t, dict)]}
        with Path('/socket/rejections.jsonl').open('a') as stream:
            stream.write(json.dumps(record) + '\n')

    def http_connect(self, flow):
        if flow.request.host not in NETWORK_HOSTS or flow.request.port != 443:
            flow.response = http.Response.make(403, b'BLACKBOX_DESTINATION_DENIED')

    def requestheaders(self, flow):
        req = flow.request
        websocket = req.headers.get('upgrade', '').lower() == 'websocket'
        allowed = req.port == 443 and allowed_request(req.host, req.method, req.path, websocket)
        if req.host in DOC_HOSTS and ('authorization' in req.headers or 'cookie' in req.headers):
            allowed = False
        if not allowed:
            flow.response = http.Response.make(403, b'BLACKBOX_ROUTE_DENIED')
        elif self.http_only and websocket and req.host in MODEL_HOSTS:
            flow.response = http.Response.make(426, b'BLACKBOX_USE_HTTP_STREAM')
        routing_cached = False
        if allowed and req.host == 'chatgpt.com' and req.method == 'GET' and req.path == '/backend-api/wham/accounts/check':
            body = self.routing_cache.get(req.headers)
            if body is not None:
                flow.metadata['blackbox_routing_cache_hit'] = True
                flow.response = http.Response.make(200, body, {'Content-Type': 'application/json', 'Cache-Control': 'no-store'})
                routing_cached = True
        # This file is private to the gateway. Query strings/bodies/headers are excluded.
        with Path('/tmp/route-audit.jsonl').open('a') as stream:
            stream.write(json.dumps({'host': req.host, 'method': req.method,
                'path': req.path.split('?', 1)[0], 'allowed': allowed,
                **({'routing_cached': True} if routing_cached else {})}) + '\n')

    def request(self, flow):
        # Do not transmit a body after a rejected requestheaders decision.
        if flow.response is not None:
            return
        req = flow.request
        if not allowed_request(req.host, req.method, req.path,
                req.headers.get('upgrade', '').lower() == 'websocket'):
            flow.response = http.Response.make(403, b'BLACKBOX_ROUTE_DENIED')
        elif req.host in MODEL_HOSTS and req.method == 'POST':
            payload = None
            try:
                payload = request_json(req)
                if not allowed_payload(payload, self.current_response_ids): raise ValueError('forbidden reference')
            except (ValueError, TypeError, UnicodeError, zstandard.ZstdError):
                self.rejection(payload)
                flow.response = http.Response.make(403, b'BLACKBOX_STATE_REFERENCE_DENIED')
            finally:
                if _malloc_trim is not None and len(req.raw_content or b'') >= 1024 * 1024:
                    del payload
                    _malloc_trim(0)

    def error(self, flow):
        if flow.request is not None and flow.error is not None and flow.request.host in MODEL_HOSTS:
            message = flow.error.msg.lower()
            if 'closed' in message or 'reset' in message:
                reason = 'connection_closed'
            elif 'timeout' in message or 'timed out' in message:
                reason = 'timeout'
            elif 'tls' in message or 'certificate' in message:
                reason = 'tls'
            else:
                reason = 'other'
            print(json.dumps({'event': 'model_proxy_error', 'reason': reason,
                'upstream_tls_ready': flow.server_conn.timestamp_tls_setup is not None,
                'response_headers_seen': flow.response is not None}), flush=True)

    def websocket_end(self, flow):
        if flow.request.host in MODEL_HOSTS:
            if flow.websocket.close_code == 1009 and flow.websocket.closed_by_client is False:
                # Let Codex fall back locally instead of resending the oversized payload.
                self.http_only = True
            print(json.dumps({'event': 'model_websocket_end',
                'code': flow.websocket.close_code,
                'closed_by_client': flow.websocket.closed_by_client}), flush=True)

    def websocket_message(self, flow):
        messages = flow.websocket.messages
        # mitmproxy retains every frame for the lifetime of the connection.
        # Keep the current message for other hooks, but release past payloads.
        del messages[:-1]
        message = messages[-1]
        if flow.request.host not in MODEL_HOSTS:
            message.drop(); flow.kill(); return
        try:
            payload = json.loads(message.content)
            if message.from_client:
                if not allowed_payload(payload, self.current_response_ids):
                    self.rejection(payload)
                    message.drop(); flow.kill()
            else:
                self.remember_response(payload)
        except (ValueError, TypeError, UnicodeError):
            self.rejection()
            message.drop(); flow.kill()

    def responseheaders(self, flow):
        # Keep Responses SSE streaming usable, without storing full response bodies.
        if 'text/event-stream' in flow.response.headers.get('content-type', ''):
            pending = bytearray()
            def observe(chunk):
                pending.extend(chunk)
                while b'\n' in pending:
                    line, _, rest = pending.partition(b'\n')
                    pending[:] = rest
                    if line.startswith(b'data: '):
                        try: self.remember_response(json.loads(line[6:]))
                        except (ValueError, TypeError, UnicodeError): pass
                if len(pending) > 2_000_000: pending.clear()
                return chunk
            flow.response.stream = observe

    def response(self, flow):
        if flow.metadata.get('blackbox_routing_cache_hit'):
            return  # Keep the original bounded lifetime; reads do not extend it.
        if flow.request.host != 'chatgpt.com' or flow.request.path != '/backend-api/wham/accounts/check' or flow.response.status_code != 200:
            return
        selected = None
        payload = None
        try:
            selected = selected_account(flow.request.headers)
            payload = json.loads(flow.response.get_content(strict=True))
            body = self.routing_cache.remember(flow.request.headers, payload)
            flow.response = http.Response.make(200, body, {'Content-Type': 'application/json', 'Cache-Control': 'no-store'})
        except (ValueError, TypeError, KeyError, IndexError, AttributeError, UnicodeError):
            # Deny before diagnostics: malformed backend data or a logging
            # failure must never expose the unfiltered account response.
            flow.response = http.Response.make(502, b'BLACKBOX_ROUTING_DATA_DENIED')
            self.routing_cache.forget(flow.request.headers)
            from urllib.parse import urlsplit
            entries = payload.get('accounts', []) if isinstance(payload, dict) else []
            if not isinstance(entries, list): entries = []
            match = [a for a in entries if isinstance(a, dict) and a.get('id') == selected]
            raw_origin = match[0].get('workspace_backend_origin', '') if match else ''
            try: origin = urlsplit(raw_origin if isinstance(raw_origin, str) else '')
            except ValueError: origin = urlsplit('')
            with Path('/socket/rejections.jsonl').open('a') as stream:
                stream.write(json.dumps({'routing_filter': True, 'account_header_present': 'chatgpt-account-id' in flow.request.headers,
                    'selected_present': bool(selected), 'matching_accounts': len(match),
                    'origin_is_https': origin.scheme == 'https', 'origin_model_host': origin.hostname in MODEL_HOSTS,
                    'origin_has_path': origin.path not in ('', '/'), 'origin_is_backend_api_path': origin.path.rstrip('/') == '/backend-api'}) + '\n')

    def done(self):
        if self.desktop:
            self.desktop.close()

    async def server_connect(self, data):
        host, port = data.server.address
        if host not in NETWORK_HOSTS or port != 443:
            data.server.error = 'BLACKBOX_DESTINATION_DENIED'
            return
        try:
            addresses = [item[4][0] for item in public_addresses(host)]
            now = monotonic()
            address = min(addresses, key=lambda ip: max(now, self.retry_after.get((host, ip), now)))
            data.server.address = (await self.desktop.endpoint(host, address)
                if self.desktop and ':' not in address else (address, 443))
            data.server.sni = host
        except (ValueError, OSError):
            data.server.error = 'BLACKBOX_NON_PUBLIC_DESTINATION'

    def tls_failed_server(self, data):
        # Let the next CLI retry try a different validated IP for the same SNI.
        # A request that might already have reached the server is never replayed here.
        conn = data.conn
        if conn.sni in NETWORK_HOSTS and conn.address is not None:
            ip, port = conn.address
            if self.desktop and ip == '127.0.0.1':
                ip = self.desktop.address_by_port.get(port, ip)
            self.retry_after[conn.sni, ip] = monotonic() + 60
            if conn.sni in MODEL_HOSTS:
                print(json.dumps({'event': 'model_upstream_tls_failed'}), flush=True)


addons = [ModelOnly()]
