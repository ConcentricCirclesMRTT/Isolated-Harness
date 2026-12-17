import asyncio
from pathlib import Path
import unittest
from unittest.mock import patch

from desktop_egress import DesktopEgress, desktop_proxy, open_public_tunnel


class DesktopEgressTests(unittest.IsolatedAsyncioTestCase):
    def test_service_address_requires_desktop_private_subnet_and_matching_resolver(self):
        with patch('socket.gethostbyname', return_value='192.168.65.1'), \
                patch.object(Path, 'read_text', return_value='nameserver 192.168.65.7\n'):
            self.assertEqual(desktop_proxy(), ('192.168.65.7', 3128))
        with patch('socket.gethostbyname', return_value='192.168.65.1'), \
                patch.object(Path, 'read_text', return_value='nameserver 8.8.8.8\n'):
            self.assertIsNone(desktop_proxy())

    async def test_only_public_ip_and_approved_host_can_get_an_endpoint(self):
        egress = DesktopEgress(('127.0.0.1', 0))
        for host, ip in [('localhost', '1.1.1.1'), ('chatgpt.com', '127.0.0.1'),
                         ('chatgpt.com', '169.254.169.254'), ('chatgpt.com', '224.0.0.1')]:
            with self.subTest(host=host, ip=ip), self.assertRaises(ValueError):
                await egress.endpoint(host, ip)
        self.assertEqual(egress.listeners, {})

    async def test_tunnel_pins_ip_and_preserves_response_after_half_close(self):
        received = []

        async def upstream(reader, writer):
            received.append(await reader.readuntil(b'\r\n\r\n'))
            writer.write(b'HTTP/1.1 200 Connection established\r\n\r\n')
            await writer.drain()
            received.append(await reader.read())
            writer.write(b'reply')
            await writer.drain()
            writer.close()

        server = await asyncio.start_server(upstream, '127.0.0.1', 0)
        async with server:
            egress = DesktopEgress(server.sockets[0].getsockname())
            try:
                endpoint = await egress.endpoint('chatgpt.com', '1.1.1.1')
                reader, writer = await asyncio.open_connection(*endpoint)
                writer.write(b'sample')
                writer.write_eof()
                self.assertEqual(await asyncio.wait_for(reader.read(), 3), b'reply')
                writer.close()
                await writer.wait_closed()
            finally:
                egress.close()
        self.assertEqual(received, [b'CONNECT 1.1.1.1:443 HTTP/1.1\r\nHost: 1.1.1.1:443\r\n\r\n', b'sample'])

    async def test_proxy_error_is_not_accepted_as_a_tunnel(self):
        async def reject(reader, writer):
            await reader.readuntil(b'\r\n\r\n')
            writer.write(b'HTTP/1.1 502 Bad Gateway\r\n\r\n')
            await writer.drain()
            writer.close()

        server = await asyncio.start_server(reject, '127.0.0.1', 0)
        async with server:
            with self.assertRaises(OSError):
                await open_public_tunnel(server.sockets[0].getsockname(), '1.1.1.1')
