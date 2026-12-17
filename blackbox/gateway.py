"""Restricted CONNECT gateway. No mounts except a fresh socket volume."""
import ipaddress
import select
import socket
import socketserver
import os

ALLOWED_HOSTS = frozenset({'api.openai.com', 'chatgpt.com'})


def parse_request(header):
    lines = header.decode('ascii').split('\r\n')
    method, authority, version = lines[0].split(' ')
    if method != 'CONNECT' or version not in ('HTTP/1.0', 'HTTP/1.1'):
        raise ValueError('CONNECT only')
    host, port = authority.rsplit(':', 1)
    if host not in ALLOWED_HOSTS or port != '443':
        raise ValueError('Destination forbidden')
    return host


def public_addresses(host):
    addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    if not addresses:
        raise ValueError('No address')
    for _, _, _, _, address in addresses:
        ip = ipaddress.ip_address(address[0])
        if not ip.is_global or ip.is_multicast or (ip.version == 6 and ip.ipv4_mapped):
            raise ValueError('Non-public destination forbidden')
    return addresses


def connect_public(host):
    # Connect to the validated numeric address: no second DNS lookup / rebinding.
    for family, kind, proto, _, address in public_addresses(host):
        remote = socket.socket(family, kind, proto)
        remote.settimeout(15)
        try:
            remote.connect(address)
            return remote
        except OSError:
            remote.close()
    raise OSError('Model service unavailable')


def relay(a, b):
    a.settimeout(30)
    b.settimeout(30)
    while True:
        readable, _, _ = select.select([a, b], [], [], 300)
        if not readable:
            return
        for current in readable:
            chunk = current.recv(65536)
            if not chunk:
                return
            (b if current is a else a).sendall(chunk)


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
            host = parse_request(header)
            with connect_public(host) as remote:
                self.request.sendall(b'HTTP/1.1 200 Connection Established\r\n\r\n')
                relay(self.request, remote)
        except (ValueError, OSError, UnicodeError):
            try:
                self.request.sendall(b'HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n')
            except OSError:
                pass


class Server(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True


if __name__ == '__main__':
    with Server('/socket/proxy.sock', Handler) as server:
        os.chmod('/socket/proxy.sock', 0o666)
        server.serve_forever()
