"""Model API allowlist: account history and file APIs are never forwarded."""
from urllib.parse import urlsplit

MODEL_HOSTS = frozenset({'chatgpt.com', 'api.openai.com'})
DOC_HOSTS = frozenset({'developers.openai.com', 'platform.openai.com', 'learn.chatgpt.com',
    'docs.python.org', 'numpy.org', 'docs.scipy.org', 'docs.sympy.org', 'pandas.pydata.org',
    'matplotlib.org', 'networkx.org', 'shapely.readthedocs.io', 'trimesh.org',
    'wiki.freecad.org', 'dev.opencascade.org', 'docs.docker.com', 'docs.mitmproxy.org',
    'playwright.dev', 'python-docx.readthedocs.io', 'pypdf.readthedocs.io',
    'pymupdf.readthedocs.io', 'openpyxl.readthedocs.io', 'xlsxwriter.readthedocs.io',
    'nodejs.org', 'developer.mozilla.org'})
NETWORK_HOSTS = MODEL_HOSTS | DOC_HOSTS


def filtered_routing(payload, selected_account):
    """Return only the selected login's technical routing; omit names and all other accounts."""
    if not selected_account or not isinstance(payload, dict): raise ValueError('Missing account selection')
    if not isinstance(payload.get('accounts'), list): raise ValueError('Invalid account collection')
    entries = [a for a in payload.get('accounts', []) if isinstance(a, dict) and a.get('id') == selected_account]
    if len(entries) != 1: raise ValueError('Account routing mismatch')
    entry = entries[0]
    backend = entry.get('workspace_backend_origin')
    if not isinstance(backend, str): raise ValueError('Unknown routing origin')
    override = entry.get('account_routing_override')
    if override not in ('NO_CONSTRAINT', 'us', 'us_cr'): raise ValueError('Unknown routing policy')
    if backend != 'NO_CONSTRAINT':
        origin = urlsplit(backend or '')
        if origin.scheme != 'https' or origin.hostname not in MODEL_HOSTS or origin.port not in (None, 443) or origin.username or origin.password or origin.path not in ('', '/') or origin.query or origin.fragment:
            raise ValueError('Unapproved model origin')
    clean = {key: entry.get(key) for key in ('id', 'plan_type', 'structure')}
    # NO_CONSTRAINT is the CLI's documented routing enum, not an account ID.
    # Config fixes its fallback origin; other accounts and profile fields stay out.
    clean.update(workspace_backend_origin=backend, account_routing_override=override,
        name=None, profile_picture_url=None)
    return {'accounts': [clean], 'default_account_id': selected_account, 'account_ordering': [selected_account]}


def allowed_request(host, method, path, websocket=False):
    if host not in NETWORK_HOSTS or not isinstance(path, str):
        return False
    parsed = urlsplit(path)
    # Reject ambiguous normalization instead of making a backend-specific guess.
    if parsed.scheme or parsed.netloc or '%' in parsed.path or '\\' in parsed.path or '..' in parsed.path or '//' in parsed.path:
        return False
    route = parsed.path
    if host in DOC_HOSTS:
        if method != 'GET' or websocket or parsed.query:
            return False
        if host == 'developers.openai.com':
            return route.startswith(('/api/docs/', '/codex/', '/plugins/', '/blog/'))
        if host in ('platform.openai.com', 'learn.chatgpt.com'):
            return route.startswith('/docs/')
        return True
    if parsed.query and not (method == 'GET' and route in ('/backend-api/codex/models', '/v1/models')):
        return False
    if host == 'chatgpt.com':
        if method == 'GET' and route == '/backend-api/wham/accounts/check':
            return True
        if method == 'GET' and route == '/backend-api/codex/models':
            return True
        if route == '/backend-api/codex/responses':
            return method == 'POST' or (method == 'GET' and websocket)
        return method == 'POST' and route == '/backend-api/codex/responses/compact'
    if method == 'GET' and route == '/v1/models':
        return True
    return method == 'POST' and route in ('/v1/responses', '/v1/responses/compact')


def allowed_payload(payload, current_response_ids=frozenset()):
    """Allow local tool calls/current-turn continuation, never server-side old state or remote inputs."""
    if not isinstance(payload, dict):
        return False
    request = payload.get('response', payload) if payload.get('type') == 'response.create' else payload
    if not isinstance(request, dict):
        return False
    if any(request.get(key) is not None for key in ('conversation', 'conversation_id', 'thread_id')):
        return False
    prior = request.get('previous_response_id')
    if prior is not None and prior not in current_response_ids:
        return False
    def local_tools(tools):
        if not isinstance(tools, list): return False
        for tool in tools:
            if not isinstance(tool, dict): return False
            kind = tool.get('type')
            if kind in ('function', 'custom'): continue
            if kind == 'namespace' and local_tools(tool.get('tools')): continue
            if kind == 'tool_search' and tool.get('execution') == 'client': continue
            return False
        return True
    if not local_tools(request.get('tools', [])): return False
    def safe(value):
        if isinstance(value, list): return all(safe(item) for item in value)
        if not isinstance(value, dict): return True
        if value.get('type') == 'item_reference': return False
        if value.get('type') in ('input_file', 'file'):
            if value.get('file_id') or value.get('file_url'): return False
        if value.get('type') in ('input_image', 'image_url'):
            url = value.get('image_url', '')
            if isinstance(url, dict): url = url.get('url', '')
            if not isinstance(url, str) or not url.startswith('data:'): return False
        return all(safe(item) for item in value.values())
    return safe(request.get('input', []))
