import io
import json
import socket
import unittest
from unittest.mock import patch
import model_dns


class ModelDnsTests(unittest.TestCase):
    def test_fake_ip_uses_https_dns_and_only_returns_public(self):
        records = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('198.18.0.22', 443))]
        def response(*args, **kwargs):
            return io.BytesIO(json.dumps({'Answer': [{'type': 1, 'data': '1.1.1.1'}]}).encode())
        with patch('model_dns.socket.getaddrinfo', return_value=records), patch('model_dns.urllib.request.urlopen', side_effect=response):
            self.assertEqual(model_dns.resolve_model_hosts(), {host: ['1.1.1.1'] for host in model_dns.HOSTS})

    def test_private_https_dns_response_rejected(self):
        records = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('198.18.0.22', 443))]
        def private(*args, **kwargs):
            return io.BytesIO(b'{"Answer":[{"type":1,"data":"127.0.0.1"}]}')
        with patch('model_dns.socket.getaddrinfo', return_value=records), patch('model_dns.urllib.request.urlopen', side_effect=private):
            with self.assertRaises(ValueError):
                model_dns.resolve_model_hosts()

    def test_https_dns_uses_second_provider_after_proxy_failure(self):
        records = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('198.18.0.22', 443))]
        answers = [OSError('proxy 503'), io.BytesIO(b'{"Answer":[{"type":1,"data":"8.8.8.8"}]}')]
        with patch('model_dns.socket.getaddrinfo', return_value=records), patch('model_dns.urllib.request.urlopen', side_effect=answers) as fetch:
            self.assertEqual(model_dns.resolve_host('chatgpt.com'), ['8.8.8.8'])
        self.assertEqual(fetch.call_args.args[0].host, 'dns.google')

    def test_required_dns_timeout_is_longer_and_errors_do_not_expose_response_text(self):
        records = [(socket.AF_INET,socket.SOCK_STREAM,6,'',('198.18.0.22',443))]
        with patch('model_dns.socket.getaddrinfo',return_value=records), patch('model_dns.urllib.request.urlopen',side_effect=TimeoutError('PRIVATE ERROR CONTENT')) as fetch:
            with self.assertRaisesRegex(ValueError,'查询超时') as raised:
                model_dns.resolve_host('api.openai.com')
        self.assertTrue(all(call.kwargs['timeout']==20 for call in fetch.call_args_list))
        self.assertNotIn('PRIVATE ERROR CONTENT',str(raised.exception))

    def test_only_failed_required_host_is_retried(self):
        import threading
        counts={host:0 for host in model_dns.HOSTS}; lock=threading.Lock()
        def answer(host,**kwargs):
            with lock:
                counts[host]+=1
                number=counts[host]
            if host=='api.openai.com' and number==1:
                raise ValueError('temporary resolver failure')
            return ['1.1.1.1']
        with patch('model_dns.resolve_host',side_effect=answer):
            self.assertEqual(model_dns.resolve_model_hosts(),{host:['1.1.1.1'] for host in model_dns.HOSTS})
        self.assertEqual(counts,{'api.openai.com':2,'chatgpt.com':1})
