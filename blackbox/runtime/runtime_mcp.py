"""Container-only dependency discovery and local-page inspection. No host bridge."""
import base64
import json
from pathlib import Path
import uuid
from mcp.server.fastmcp import FastMCP, Image

ROOT = Path('/opt/blackbox')
mcp = FastMCP('blackbox-runtime', log_level='ERROR')


def allowed_file(path):
    p = Path(path).resolve(strict=True)
    if not p.is_file() or not any(p.is_relative_to(root) for root in (Path('/input'), Path('/output'))):
        raise ValueError('Only this run input/output files are allowed.')
    return p


@mcp.tool()
def load_workspace_dependencies() -> dict:
    """Return the clean, read-only bundled Node/Python/LibreOffice/CAD runtime paths."""
    return {
        'profile': 'capable-history-isolated-v1',
        'node': '/usr/local/bin/node', 'node_modules': str(ROOT / 'node_modules'),
        'python': '/opt/pdf/bin/python', 'override_bin_dir': str(ROOT / 'bin'),
        'fallback_bin_dir': '/usr/bin', 'libreoffice': '/usr/bin/soffice',
        'chromium': '/usr/bin/chromium',
        'freecad_python': '/opt/blackbox/freecad_python.py',
        'skills': str(ROOT / 'skills'), 'python_lock': str(ROOT / 'python-lock.txt'),
        'usage': 'Use these paths. Work under /output. Use require() with NODE_PATH or createRequire from /opt/blackbox/package.json for JS imports. Avoid symlinks in deliverables. Bundled skills are read-only. No host app/connector is exposed.'
    }


@mcp.tool()
def read_public_document(url: str) -> dict:
    """Read HTTPS technical documentation from approved publisher domains, without account credentials/cookies. No arbitrary web search or project repositories."""
    import urllib.request
    from urllib.parse import urlsplit
    # The TLS gateway independently enforces this same allowlist.
    hosts = {'developers.openai.com', 'platform.openai.com', 'learn.chatgpt.com', 'docs.python.org',
        'numpy.org', 'docs.scipy.org', 'docs.sympy.org', 'pandas.pydata.org', 'matplotlib.org',
        'networkx.org', 'shapely.readthedocs.io', 'trimesh.org', 'wiki.freecad.org',
        'dev.opencascade.org', 'docs.docker.com', 'docs.mitmproxy.org', 'playwright.dev',
        'python-docx.readthedocs.io', 'pypdf.readthedocs.io', 'pymupdf.readthedocs.io',
        'openpyxl.readthedocs.io', 'xlsxwriter.readthedocs.io', 'nodejs.org', 'developer.mozilla.org'}
    parts = urlsplit(url)
    if parts.scheme != 'https' or parts.hostname not in hosts or parts.port not in (None, 443) or parts.username or parts.password or parts.query:
        raise ValueError('Only approved public HTTPS documentation is allowed, without credentials or query strings.')
    request = urllib.request.Request(url, headers={'User-Agent': 'Blackbox-Documentation/1.0'})
    with urllib.request.urlopen(request, timeout=30) as response:
        raw = response.read(2_000_001)
        if len(raw) > 2_000_000:
            raise ValueError('Documentation page exceeds 2 MB.')
        content_type = response.headers.get('content-type', '')
        if not any(value in content_type for value in ('text/', 'application/json', 'application/xml')):
            raise ValueError('Expected a public text documentation page.')
        from bs4 import BeautifulSoup
        content = raw.decode('utf-8', errors='replace')
        if 'html' in content_type:
            soup = BeautifulSoup(content, 'html.parser')
            for element in soup(['script', 'style', 'nav', 'header', 'footer']): element.decompose()
            content = soup.get_text('\n', strip=True)
        return {'url': url, 'content_type': content_type, 'text': content[:60000]}


@mcp.tool()
async def browser_inspect_local_page(path: str, click_selectors: list[str] | None = None) -> list:
    """Open this run HTML in a fresh Chromium context, optionally click CSS selectors, return text and screenshot. Host browser/history and external URLs are unavailable."""
    from playwright.async_api import async_playwright
    from urllib.parse import urlsplit, unquote
    p = allowed_file(path)
    if p.suffix.lower() not in ('.html', '.htm'):
        raise ValueError('Expected a local HTML file.')
    blocked = []
    errors = []
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(executable_path='/usr/bin/chromium',
            args=['--no-sandbox', '--disable-dev-shm-usage', '--allow-file-access-from-files', '--no-proxy-server'])
        try:
            context = await browser.new_context(viewport={'width': 1440, 'height': 1000})
            async def route_request(route):
                parts = urlsplit(route.request.url)
                if parts.scheme in ('data', 'blob'):
                    await route.continue_()
                    return
                if parts.scheme == 'file':
                    try:
                        allowed_file(unquote(parts.path))
                        await route.continue_()
                        return
                    except (ValueError, OSError):
                        pass
                blocked.append(route.request.url[:300])
                await route.abort()
            await context.route('**/*', route_request)
            page = await context.new_page()
            page.on('pageerror', lambda error: errors.append(str(error)[:500]))
            await page.goto(p.as_uri(), wait_until='load', timeout=30000)
            for selector in (click_selectors or []):
                await page.locator(selector).first.click(timeout=5000)
            await page.wait_for_timeout(300)
            title = await page.title()
            content = (await page.locator('body').inner_text())[:14000]
            png = await page.screenshot(full_page=False)
            dest = Path('/output/.browser')
            dest.mkdir(exist_ok=True)
            screenshot = dest / (str(uuid.uuid4()) + '.png')
            screenshot.write_bytes(png)
            return [json.dumps({'title': title, 'text': content, 'screenshot': str(screenshot),
                'page_errors': errors, 'blocked_requests': blocked}, ensure_ascii=False),
                Image(data=png, format='png')]
        finally:
            await browser.close()


if __name__ == '__main__':
    mcp.run(transport='stdio')
