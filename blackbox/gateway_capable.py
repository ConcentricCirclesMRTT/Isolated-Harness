"""Unix transport into an ephemeral, route-filtered model TLS proxy."""
import os
from pathlib import Path
import shutil
import socket
import socketserver
import subprocess
import time
from gateway import relay
from route_policy import NETWORK_HOSTS


def parse_request(header):
    lines = header.decode('ascii').split('\r\n')
    method, authority, version = lines[0].split(' ')
    host, port = authority.rsplit(':', 1)
    if method != 'CONNECT' or version not in ('HTTP/1.0', 'HTTP/1.1') or host not in NETWORK_HOSTS or port != '443':
        raise ValueError('Destination forbidden')
    return host


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.settimeout(15)
        try:
            header = b''
            while not header.endswith(b'\r\n\r\n'):
                chunk = self.request.recv(1)
                if not chunk or len(header) >= 8192:
                    raise ValueError('Invalid proxy header')
                header += chunk
            parse_request(header)
            with socket.create_connection(('127.0.0.1', 8080), timeout=15) as remote:
                remote.sendall(header)
                relay(self.request, remote)
        except (ValueError, OSError, UnicodeError):
            try:
                self.request.sendall(b'HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n')
            except OSError:
                pass


class Server(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True


def start_proxy(private):
    proxy = subprocess.Popen(['mitmdump', '-q', '--listen-host', '127.0.0.1',
        '--listen-port', '8080', '--set', f'confdir={private}',
        '--set', 'connection_strategy=lazy', '--set', 'upstream_cert=false',
        '--set', 'ssl_insecure=false', '-s', '/app/model_api_filter.py'],
        stderr=subprocess.DEVNULL)
    try:
        cert = private / 'mitmproxy-ca-cert.pem'
        for _ in range(200):
            if proxy.poll() is not None:
                raise RuntimeError('Filtered model gateway failed')
            if cert.is_file():
                try:
                    with socket.create_connection(('127.0.0.1', 8080), timeout=.1):
                        return proxy
                except OSError:
                    pass
            time.sleep(.05)
        raise RuntimeError('Filtered model gateway not ready')
    except BaseException:
        stop_proxy(proxy)
        raise


def stop_proxy(proxy):
    if proxy.poll() is None:
        proxy.terminate()
        try:
            proxy.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proxy.kill()
            proxy.wait()


def main():
    private = Path('/tmp/mitm-private')
    private.mkdir(mode=0o700)
    proxy = start_proxy(private)
    try:
        # Export only the public trust certificate. The private key stays in gateway tmpfs.
        shutil.copyfile(private / 'mitmproxy-ca-cert.pem', '/socket/ca.pem')
        os.chmod('/socket/ca.pem', 0o644)
        with Server('/socket/proxy.sock', Handler) as server:
            os.chmod('/socket/proxy.sock', 0o666)
            server.timeout = .5
            while True:
                if proxy.poll() is not None:
                    print('Filtered model proxy exited; restarting with the same CA', flush=True)
                    proxy = start_proxy(private)
                server.handle_request()
    finally:
        stop_proxy(proxy)


if __name__ == '__main__':
    main()
