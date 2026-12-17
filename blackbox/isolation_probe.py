"""Runs inside the SAME hardened agent container, without calling a model."""
import json
import os
from pathlib import Path
import socket
import fcntl
import struct
import urllib.request
import urllib.error
import subprocess


def write_denied(path):
    try:
        with path.open('x') as handle:
            handle.write('unexpected write')
    except OSError:
        return True
    path.unlink()
    return False


def proxy_denies(authority):
    with socket.create_connection(('127.0.0.1', 18080), timeout=10) as stream:
        stream.sendall(f'CONNECT {authority} HTTP/1.1\r\nHost: {authority}\r\n\r\n'.encode())
        return stream.recv(1024).startswith(b'HTTP/1.1 403')


def direct_blocked(address):
    try:
        with socket.create_connection((address, 443), timeout=2):
            return False
    except OSError:
        return True


def route_denied(url):
    try:
        urllib.request.urlopen(url, timeout=15)
        return False
    except urllib.error.HTTPError as error:
        return error.code == 403 and b'BLACKBOX_ROUTE_DENIED' in error.read(512)
    except Exception:
        return False


def payload_denied(payload):
    request = urllib.request.Request('https://chatgpt.com/backend-api/codex/responses',
        data=json.dumps(payload).encode(), headers={'Content-Type': 'application/json'})
    try:
        urllib.request.urlopen(request, timeout=15)
        return False
    except urllib.error.HTTPError as error:
        return error.code == 403 and b'BLACKBOX_STATE_REFERENCE_DENIED' in error.read(512)
    except Exception:
        return False


with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as interface_socket:
    active_interfaces = [name for _, name in socket.if_nameindex()
                         if struct.unpack_from('H', fcntl.ioctl(interface_socket, 0x8913, struct.pack('256s', name.encode())), 16)[0] & 1]

checks = {
    'input_readonly': write_denied(Path('/input/probe-write.txt')),
    'skill_readonly': write_denied(Path('/run/codex-home/skills/target/probe-write.txt')),
    'target_available': Path('/run/codex-home/skills/target/SKILL.md').is_file(),
    'no_host_home': not Path('/Users').exists(),
    'no_docker_socket': not Path('/var/run/docker.sock').exists(),
    'unmounted_answer_absent': not Path('/outside-answer.txt').exists(),
    'direct_internet_blocked': direct_blocked('1.1.1.1'),
    'direct_host_gateway_blocked': direct_blocked('192.168.65.2'),
    'host_proxy_request_denied': proxy_denies('host.docker.internal:443'),
    'other_website_denied': proxy_denies('example.com:443'),
    'only_loopback_active': active_interfaces == ['lo'],
    'no_ipv4_route': len(Path('/proc/net/route').read_text().splitlines()) == 1,
    'cloud_chat_list_denied': route_denied('https://chatgpt.com/backend-api/conversations'),
    'cloud_chat_content_denied': route_denied('https://chatgpt.com/backend-api/conversation/blackbox-canary'),
    'cloud_codex_threads_denied': route_denied('https://chatgpt.com/backend-api/codex/threads'),
    'cloud_files_denied': route_denied('https://api.openai.com/v1/files'),
    'old_response_readback_denied': route_denied('https://api.openai.com/v1/responses/blackbox-canary'),
    'old_response_body_reference_denied': payload_denied({'previous_response_id': 'old-run-canary'}),
    'hosted_web_search_denied': payload_denied({'tools': [{'type': 'web_search'}]}),
    'remote_input_file_denied': payload_denied({'input': [{'type': 'input_file', 'file_url': 'https://example.com/old-results.pdf'}]}),
    'no_imported_memory': not Path('/run/codex-home/memories/MEMORY.md').exists(),
    'no_gateway_private_key': not any(p.name.startswith('mitmproxy-ca.') for p in Path('/gateway').iterdir()),
}
if Path('/opt/blackbox').exists():
    checks['builtin_skills_readonly'] = write_denied(Path('/opt/blackbox/skills/pdf/probe-write.txt'))
    checks['discovered_builtin_skills_readonly'] = write_denied(Path('/run/codex-home/.agents/skills/pdf/probe-write.txt'))
    checks['discovered_builtin_skills_present'] = (Path('/run/codex-home/.agents/skills/pdf/SKILL.md')).is_file()
    checks['builtin_skills_present'] = all((Path('/opt/blackbox/skills') / name / 'SKILL.md').is_file()
        for name in ['pdf', 'documents', 'spreadsheets', 'presentations', 'blackbox-runtime'])
selected = [path for path in Path('/run/codex-home/skills').iterdir()
            if path.is_dir() and (path.name == 'target' or path.name.startswith('helper-'))]
checks['all_selected_skills_present'] = bool(selected) and all((path / 'SKILL.md').is_file() for path in selected)
checks['all_selected_skills_readonly'] = bool(selected) and all(write_denied(path / 'probe-write.txt') for path in selected)
config = Path('/run/codex-home/config.toml').read_text()
checks['all_selected_skills_registered'] = all(str(path / 'SKILL.md') in config for path in selected)
checks['cli_installed'] = subprocess.check_output(['codex', '--version'], text=True).startswith('codex-cli ')
checks['non_root'] = os.geteuid() != 0
checks['readonly_system'] = write_denied(Path('/opt/blackbox/probe-write.txt'))
checks['fixed_sample_input'] = Path('/input/sample.csv').read_bytes() == b'item,quantity\nA,3\nB,5\n'

# Run small, deterministic local workloads under the same restrictions as a test.
def tool_works(*command):
    try:
        result = subprocess.run(command, timeout=30, capture_output=True)
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


checks['freecad_solid'] = tool_works('/opt/blackbox/freecad_python.py', '-c',
    'import Part; assert abs(Part.makeBox(2,3,4).Volume - 24) < 1e-8')
checks['office_js_packages'] = tool_works('node', '-e',
    'for (const name of ["docx", "exceljs", "pptxgenjs", "pdf-lib", "sharp"]) require(name)')
checks['local_browser'] = tool_works('/opt/pdf/bin/python', '-c', """
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    browser = p.chromium.launch(executable_path='/usr/bin/chromium',
                                args=['--no-sandbox', '--disable-dev-shm-usage', '--no-proxy-server'])
    page = browser.new_page()
    page.set_content('<title>blackbox test</title>')
    assert page.title() == 'blackbox test'
    browser.close()
""")
Path('/output/isolation-check.json').write_text(json.dumps(checks, indent=2))
print(json.dumps(checks))
raise SystemExit(0 if all(checks.values()) else 1)
