import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
import urllib.error
from unittest.mock import patch

import account_preflight
from routing_cache import RoutingCache


def routing(account='selected'):
    return {'accounts': [{'id':account,'name':'PRIVATE NAME','profile_picture_url':'PRIVATE AVATAR',
                          'workspace_backend_origin':'NO_CONSTRAINT','account_routing_override':'NO_CONSTRAINT'},
                         {'id':'other','name':'PRIVATE OTHER'}]}


class RoutingCacheTests(unittest.TestCase):
    def setUp(self):
        self.now=10
        self.cache=RoutingCache(clock=lambda:self.now)
        self.headers={'authorization':'Bearer secret-token','chatgpt-account-id':'selected'}

    def test_retains_only_selected_technical_fields_and_binds_owner_and_credential(self):
        body=self.cache.remember(self.headers,routing())
        self.assertNotIn(b'PRIVATE',body)
        self.assertNotIn(b'secret-token',body)
        self.assertEqual(len(json.loads(body)['accounts']),1)
        self.assertEqual(self.cache.get(self.headers),body)
        self.assertIsNone(self.cache.get({**self.headers,'chatgpt-account-id':'other'}))
        self.assertIsNone(self.cache.get({**self.headers,'authorization':'Bearer rotated-token'}))
        self.assertIsNone(RoutingCache().get(self.headers))

    def test_expiry_is_not_extended_by_reads(self):
        self.cache.remember(self.headers,routing())
        self.now=129
        self.assertIsNotNone(self.cache.get(self.headers))
        self.now=130
        self.assertIsNone(self.cache.get(self.headers))

    def test_invalid_identity_and_backend_never_populate_cache(self):
        invalid=routing();invalid['accounts'][0]['workspace_backend_origin']='https://host.docker.internal'
        with self.assertRaises(ValueError):self.cache.remember(self.headers,invalid)
        with self.assertRaises(ValueError):self.cache.remember({},routing())
        self.assertIsNone(self.cache.get(self.headers))


class AccountPreflightTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.home=Path(self.temp.name)
        (self.home/'auth.json').write_text(json.dumps({'tokens':{'access_token':'SENSITIVE_TOKEN','account_id':'selected'}}))
        self.out=io.StringIO();self.errors=io.StringIO()

    def response(self):
        cache=RoutingCache()
        clean=cache.remember({'authorization':'Bearer fixture','chatgpt-account-id':'selected'},routing())
        return io.BytesIO(clean)

    def invoke(self):
        with contextlib.redirect_stdout(self.out),contextlib.redirect_stderr(self.errors):
            return account_preflight.main(self.home)

    def test_success_uses_only_fixed_routing_endpoint_and_logs_no_credentials(self):
        with patch('account_preflight.urllib.request.urlopen',return_value=self.response()) as fetch:
            self.assertEqual(self.invoke(),0)
        request=fetch.call_args.args[0]
        self.assertEqual(request.full_url,account_preflight.ROUTING_URL)
        self.assertEqual(fetch.call_args.kwargs['timeout'],35)
        self.assertNotIn('SENSITIVE_TOKEN',self.out.getvalue()+self.errors.getvalue())
        self.assertNotIn('PRIVATE',self.out.getvalue()+self.errors.getvalue())

    def test_transient_failure_retries_before_any_task_is_submitted(self):
        with patch('account_preflight.urllib.request.urlopen',side_effect=[TimeoutError(),self.response()]) as fetch:
            self.assertEqual(self.invoke(),0)
        self.assertEqual(fetch.call_count,2)

    def test_auth_failure_stops_without_replaying_or_exposing_error_body(self):
        error=urllib.error.HTTPError(account_preflight.ROUTING_URL,401,'PRIVATE BODY',{},None)
        with patch('account_preflight.urllib.request.urlopen',side_effect=error) as fetch:
            self.assertEqual(self.invoke(),79)
        self.assertEqual(fetch.call_count,1)
        self.assertNotIn('PRIVATE BODY',self.errors.getvalue())

    def test_unfiltered_workspaces_and_api_key_mode(self):
        with patch('account_preflight.urllib.request.urlopen',return_value=io.BytesIO(json.dumps(routing()).encode())):
            self.assertEqual(self.invoke(),79)
        (self.home/'auth.json').write_text(json.dumps({'OPENAI_API_KEY':'SENSITIVE_KEY'}))
        with patch('account_preflight.urllib.request.urlopen') as fetch:
            self.assertEqual(self.invoke(),0)
            fetch.assert_not_called()
