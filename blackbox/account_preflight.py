"""Run inside the offline agent, before starting Codex or submitting a prompt."""
import json
import os
from pathlib import Path
import sys
import urllib.error
import urllib.request
from urllib.parse import urlsplit

ROUTING_URL = 'https://chatgpt.com/backend-api/wham/accounts/check'


def validate_routing(data, account):
    if not isinstance(data, dict) or not isinstance(data.get('accounts'), list):
        raise ValueError('Invalid routing data')
    accounts = data['accounts']
    if len(accounts) != 1 or accounts[0].get('id') != account:
        raise ValueError('Unexpected workspace')
    entry = accounts[0]
    if entry.get('account_routing_override') not in ('NO_CONSTRAINT', 'us', 'us_cr'):
        raise ValueError('Invalid routing override')
    origin = entry.get('workspace_backend_origin')
    if origin != 'NO_CONSTRAINT':
        parsed = urlsplit(origin or '')
        if (parsed.scheme != 'https' or parsed.hostname not in ('chatgpt.com', 'api.openai.com')
                or parsed.port not in (None, 443) or parsed.username or parsed.password
                or parsed.path not in ('', '/') or parsed.query or parsed.fragment):
            raise ValueError('Invalid routing origin')


def main(home=None):
    home = Path(home or os.environ.get('CODEX_HOME', '/run/codex-home'))
    try:
        auth = json.loads((home / 'auth.json').read_text())
    except (OSError, ValueError):
        print('BLACKBOX_AUTH_EMPTY: 临时登录文件不可用，请重新打开本轮。', file=sys.stderr)
        return 78
    if not isinstance(auth, dict):
        return 78
    tokens = auth.get('tokens') or {}
    if not isinstance(tokens, dict):
        return 78
    if not tokens:
        if auth.get('OPENAI_API_KEY'):
            return 0  # API-key mode does not use ChatGPT workspace discovery.
        print('BLACKBOX_AUTH_EMPTY: 临时登录文件缺少授权。', file=sys.stderr)
        return 78
    token, account = tokens.get('access_token'), tokens.get('account_id')
    if not isinstance(token, str) or not token or not isinstance(account, str) or not account:
        print('BLACKBOX_AUTH_EMPTY: 临时登录文件缺少账号授权。', file=sys.stderr)
        return 78
    print('正在确认本轮账号连接，完成后打开 Codex…', flush=True)
    reason = '连接或响应失败'
    for attempt in range(2):
        try:
            request = urllib.request.Request(ROUTING_URL, headers={
                'Authorization': 'Bearer ' + token, 'ChatGPT-Account-Id': account,
                'Accept': 'application/json', 'User-Agent': 'blackbox-account-preflight'})
            with urllib.request.urlopen(request, timeout=35) as response:
                validate_routing(json.load(response), account)
            print('本轮账号连接已确认，正在打开 Codex。', flush=True)
            return 0
        except urllib.error.HTTPError as error:
            reason = f'HTTP {error.code}'
            if error.code in (401, 403):
                break
        except (TimeoutError, OSError):
            reason = '连接超时或中断'
        except (ValueError, TypeError, AttributeError):
            reason = '账号路由校验未通过'
            break
        if attempt == 0:
            print('本轮账号连接暂未完成，正在重试一次…', flush=True)
    print(f'BLACKBOX_ACCOUNT_PREFLIGHT: {reason}。尚未提交任务，请稍后重开本轮。', file=sys.stderr)
    return 79


if __name__ == '__main__':
    raise SystemExit(main())
