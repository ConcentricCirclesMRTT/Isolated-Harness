import socket
import unittest
from unittest.mock import patch
import gateway


class GatewayTests(unittest.TestCase):
    def test_allow_model_only(self):
        self.assertEqual(gateway.parse_request(b'CONNECT api.openai.com:443 HTTP/1.1\r\n\r\n'), 'api.openai.com')
        for target in ['host.docker.internal:443', '127.0.0.1:443', 'chatgpt.com.evil.com:443',
                       'api.openai.com:80', '10.0.0.1:443', '[::1]:443', 'example.com:443']:
            with self.subTest(target=target), self.assertRaises(ValueError):
                gateway.parse_request(f'CONNECT {target} HTTP/1.1\r\n\r\n'.encode())

    def test_http_and_malformed_rejected(self):
        for request in [b'GET http://api.openai.com/ HTTP/1.1\r\n\r\n', b'CONNECT bad\r\n\r\n']:
            with self.assertRaises(ValueError):
                gateway.parse_request(request)

    def test_private_dns_rejected(self):
        for address in ['127.0.0.1', '10.0.0.1', '192.168.1.1', '169.254.169.254', '::1', 'fc00::1', '224.0.0.1']:
            with patch('gateway.socket.getaddrinfo', return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, '', (address, 443))]):
                with self.assertRaises(ValueError):
                    gateway.public_addresses('api.openai.com')

    def test_connect_uses_validated_numeric_address(self):
        with patch('gateway.socket.getaddrinfo', return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('1.1.1.1', 443))]) as dns:
            with patch('gateway.socket.socket') as sock:
                gateway.connect_public('api.openai.com')
                sock.return_value.connect.assert_called_once_with(('1.1.1.1', 443))
                dns.assert_called_once()
