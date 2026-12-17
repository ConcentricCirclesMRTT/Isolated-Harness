"""Recover a confirmed, idle Docker Desktop transmit-queue stall on macOS."""
import contextlib
from datetime import datetime
import fcntl
import ipaddress
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import time


VM_LOG = Path.home() / 'Library/Containers/com.docker.docker/Data/log/vm/init.log'
LOCK = Path.home() / 'Library/Caches/blackbox-launcher/docker-network.lock'
PROBE = """import asyncio, errno, socket, ssl, sys
only_unreachable = True
for address in sys.argv[2:]:
    try:
        with socket.create_connection((address, 443), timeout=3) as sock:
            if sys.argv[1] == "tls":
                with ssl.create_default_context().wrap_socket(sock, server_hostname="chatgpt.com"):
                    pass
            sys.exit(0)
    except OSError as error:
        if error.errno not in (errno.EHOSTUNREACH, errno.ENETUNREACH):
            only_unreachable = False
async def desktop_tls():
    try:
        from desktop_egress import desktop_proxy, open_public_tunnel
    except ImportError:
        return False
    proxy = desktop_proxy()
    if not proxy:
        return False
    for address in sys.argv[2:]:
        writer = None
        try:
            _, writer = await asyncio.wait_for(open_public_tunnel(proxy, address), 4)
            await asyncio.wait_for(writer.start_tls(ssl.create_default_context(), server_hostname="chatgpt.com"), 4)
            return True
        except (OSError, ValueError, EOFError, asyncio.LimitOverrunError, asyncio.TimeoutError):
            continue
        finally:
            if writer is not None:
                writer.close()
    return False
sys.exit(0 if asyncio.run(desktop_tls()) else (73 if only_unreachable else 2))
"""


def recent_stall(log, now):
    try:
        with log.open('rb') as stream:
            stream.seek(max(0, os.fstat(stream.fileno()).st_size - 131072))
            lines = stream.read().splitlines()
    except OSError:
        return False
    for line in reversed(lines):
        if b'virtio_net' not in line or b'NETDEV WATCHDOG' not in line or b'transmit queue' not in line:
            continue
        try:
            entry = json.loads(line)
            stamp = datetime.fromisoformat(entry['time'][:19] + '+00:00').timestamp()
            if entry['component'] == 'kmsg' and 0 <= now - stamp <= 180:
                return True
        except (ValueError, KeyError, TypeError):
            continue
    return False


def docker(*args, timeout=10):
    return subprocess.run(['docker', *args], capture_output=True, text=True, timeout=timeout)


def engine_idle():
    result = docker('ps', '--quiet')
    return result.returncode == 0 and not result.stdout.strip()


def host_tls_available(addresses):
    context = ssl.create_default_context()
    for address in addresses:
        try:
            with socket.create_connection((address, 443), timeout=3) as raw:
                with context.wrap_socket(raw, server_hostname='chatgpt.com'):
                    return True
        except OSError:
            continue
    return False


def repair_if_idle(lock, image, addresses):
    now = time.time()
    if not recent_stall(VM_LOG, now) or os.environ.get('DOCKER_HOST') or not addresses:
        return
    if not all(ipaddress.IPv4Address(ip).is_global for ip in addresses):
        return
    context = docker('context', 'inspect', '--format', '{{.Name}} {{.Endpoints.docker.Host}}')
    if context.returncode or not context.stdout.startswith('desktop-linux unix://'):
        return
    if not engine_idle() or not host_tls_available(addresses):
        return
    probe = ['run', '--pull=never', '--rm', '--network=bridge', '--read-only', '--cap-drop=ALL',
             '--security-opt=no-new-privileges', '--entrypoint', 'python3', image, '-c', PROBE]
    if docker(*probe, 'tcp', *addresses, timeout=30).returncode != 73 or not engine_idle():
        return
    lock.seek(0)
    last = lock.read().strip()
    if last.isdecimal() and now - int(last) < 600:
        raise ValueError('Docker 网卡仍无路由，最近十分钟已自动修复过一次。本轮未提交。')
    lock.seek(0)
    lock.truncate()
    lock.write(str(int(now)))
    lock.flush()
    print('已确认 Docker 虚拟网卡卡住，且当前没有运行容器。正在重启 Docker 一次…', flush=True)
    # On macOS the previous VM may take several minutes to release Docker.raw.
    # Let Desktop finish its own recovery without issuing a second restart.
    docker('desktop', 'restart', '--timeout', '300', timeout=315)
    if docker(*probe, 'tls', *addresses, timeout=30).returncode != 0:
        raise ValueError('Docker 网络自修复未通过，本轮未提交。请查看 Docker Desktop 的启动状态。')
    print('Docker 网络探测已通过，继续使用本轮输入和对话。', flush=True)


@contextlib.contextmanager
def startup_guard(image, addresses):
    if sys.platform != 'darwin' or os.environ.get('BLACKBOX_IDLE_REPAIR') != '1':
        yield
        return
    LOCK.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with LOCK.open('a+', encoding='ascii') as lock:
        # Launches share the lock while their containers are starting/running.
        # Only a sole launcher can perform recovery; others can still run together.
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            pass
        else:
            repair_if_idle(lock, image, addresses)
        fcntl.flock(lock, fcntl.LOCK_SH)
        yield
