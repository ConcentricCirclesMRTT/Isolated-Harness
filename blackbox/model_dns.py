"""Resolve only the two model hosts; bypass local fake-IP DNS with verified HTTPS DNS."""
import ipaddress
import json
import socket
import sys
import urllib.request
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from route_policy import DOC_HOSTS

HOSTS = ('api.openai.com', 'chatgpt.com')
HTTPS_DNS_ENDPOINTS = ('https://cloudflare-dns.com/dns-query', 'https://dns.google/resolve')


def is_public(value):
    ip = ipaddress.ip_address(value)
    return ip.is_global and not ip.is_multicast


def resolve_host(host, timeout=20):
    failures = []
    try:
        addresses = sorted({r[4][0] for r in socket.getaddrinfo(host, 443, family=socket.AF_INET, type=socket.SOCK_STREAM)})
    except OSError:
        addresses = []
    if addresses and all(is_public(ip) for ip in addresses):
        return addresses
    for endpoint in HTTPS_DNS_ENDPOINTS:
        request = urllib.request.Request(f'{endpoint}?name={host}&type=A',
            headers={'Accept': 'application/dns-json'})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                data = json.load(response)
            addresses = sorted({r['data'] for r in data.get('Answer', []) if r.get('type') == 1})
            if addresses and all(is_public(ip) for ip in addresses):
                return addresses
            failures.append('DNS 未返回可用公网地址')
        except urllib.error.HTTPError as error:
            failures.append(f'HTTP {error.code}')
        except (TimeoutError, socket.timeout):
            failures.append('查询超时')
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            failures.append('查询连接或响应失败')
    raise ValueError(f'无法取得受限服务的公网地址：{host}（' + '；'.join(failures) + '）')


def resolve_model_hosts(include_docs=False):
    result = {}
    pending = list(HOSTS)
    errors = {}
    def required(host):
        try: return host, resolve_host(host)
        except (ValueError, OSError) as error: return host, error
    for attempt in range(2):
        with ThreadPoolExecutor(max_workers=len(HOSTS)) as pool:
            for host, answer in pool.map(required, pending):
                if isinstance(answer, Exception):
                    errors[host] = answer
                else:
                    result[host] = answer
        pending = [host for host in HOSTS if host not in result]
        if not pending:
            break
        if attempt == 0:
            print('模型服务地址查询暂未成功，正在自动重试一次…', file=sys.stderr, flush=True)
    if pending:
        raise ValueError('；'.join(str(errors[host]) for host in pending))
    if include_docs:
        def optional(host):
            try: return host, resolve_host(host, timeout=10)
            except (ValueError, OSError): return host, None
        with ThreadPoolExecutor(max_workers=8) as pool:
            for host, addresses in pool.map(optional, sorted(DOC_HOSTS)):
                if addresses: result[host] = addresses
    return result


if __name__ == '__main__':
    print(json.dumps(resolve_model_hosts()))
