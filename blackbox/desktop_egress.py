"""Carry allowlisted TLS through Docker Desktop's internal HTTP proxy."""
import asyncio
from contextlib import suppress
import ipaddress
from pathlib import Path
import socket

from route_policy import NETWORK_HOSTS


def desktop_proxy():
    # On the Desktop bridge the resolver is on the VM's services interface.
    # Use it only on the expected private Desktop subnet and service address.
    try:
        gateway = ipaddress.IPv4Address(socket.gethostbyname('gateway.docker.internal'))
        network = ipaddress.IPv4Network((gateway, 24), strict=False)
        private = ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')
        if not any(network.subnet_of(ipaddress.IPv4Network(n)) for n in private):
            return None
        service = network.network_address + 7
        nameservers = [line.split()[:2] for line in Path('/etc/resolv.conf').read_text().splitlines()]
        if gateway == network.network_address + 1 and ['nameserver', str(service)] in nameservers:
            return str(service), 3128
    except (OSError, ValueError):
        pass
    return None


async def open_public_tunnel(proxy, address):
    ip = ipaddress.IPv4Address(address)
    if not ip.is_global or ip.is_multicast:
        raise ValueError('Expected public address')
    reader, writer = await asyncio.open_connection(*proxy, limit=8192)
    try:
        authority = f'{ip}:443'
        writer.write(f'CONNECT {authority} HTTP/1.1\r\nHost: {authority}\r\n\r\n'.encode('ascii'))
        await writer.drain()
        headers = await reader.readuntil(b'\r\n\r\n')
        status = headers.split(b'\r\n', 1)[0].split()
        if len(status) < 2 or status[0] not in (b'HTTP/1.0', b'HTTP/1.1') or status[1] != b'200':
            raise OSError('Desktop proxy refused CONNECT')
        return reader, writer
    except BaseException:
        writer.close()
        raise


async def copy_stream(reader, writer):
    while chunk := await reader.read(65536):
        writer.write(chunk)
        await writer.drain()
    writer.write_eof()


class DesktopEgress:
    def __init__(self, proxy):
        self.proxy = proxy
        self.listeners = {}
        self.address_by_port = {}
        self.lock = asyncio.Lock()

    async def endpoint(self, host, address):
        # The original gateway selected this numeric IP from public_addresses(host).
        # A listener has exactly one destination. No caller supplies a target on the wire.
        if host not in NETWORK_HOSTS:
            raise ValueError('Expected an allowlisted host')
        ip = ipaddress.IPv4Address(address)
        if not ip.is_global or ip.is_multicast:
            raise ValueError('Expected public address')
        async with self.lock:
            if address not in self.listeners:
                server = await asyncio.start_server(
                    lambda r, w: self.forward(address, r, w), '127.0.0.1', 0)
                self.listeners[address] = server
                self.address_by_port[server.sockets[0].getsockname()[1]] = address
            return self.listeners[address].sockets[0].getsockname()

    async def forward(self, address, client, downstream):
        upstream = None
        tasks = []
        try:
            try:
                remote, upstream = await asyncio.wait_for(open_public_tunnel(self.proxy, address), 6)
            except (OSError, EOFError, asyncio.LimitOverrunError, asyncio.TimeoutError):
                # No TLS bytes have been sent yet. Preserve the ordinary route where available.
                remote, upstream = await asyncio.wait_for(asyncio.open_connection(address, 443), 8)
            tasks = [asyncio.create_task(copy_stream(client, upstream)),
                     asyncio.create_task(copy_stream(remote, downstream))]
            await asyncio.gather(*tasks)
        except (OSError, EOFError, asyncio.TimeoutError):
            pass
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            for writer in (downstream, upstream):
                if writer is not None:
                    writer.close()
                    with suppress(OSError):
                        await writer.wait_closed()

    def close(self):
        for server in self.listeners.values():
            server.close()
