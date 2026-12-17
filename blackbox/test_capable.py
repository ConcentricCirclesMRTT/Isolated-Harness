import json
from pathlib import Path
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import blackbox
from route_policy import allowed_request, allowed_payload, filtered_routing

NODE = os.environ.get('BLACKBOX_TEST_NODE') or shutil.which('node')


class RouteTests(unittest.TestCase):
    def test_routing_handshake_exposes_only_selected_account_without_profile(self):
        selected = {'id': 'selected', 'name': 'PRIVATE NAME', 'structure': 'personal', 'plan_type': 'pro',
            'workspace_backend_origin': 'NO_CONSTRAINT', 'account_routing_override': 'NO_CONSTRAINT',
            'profile_picture_url': 'https://old-project.example/private.png', 'old_context': 'PRIVATE OLD CONTENT'}
        clean = filtered_routing({'accounts': [selected, {'id': 'other', 'name': 'OTHER NAME'}]}, 'selected')
        encoded = json.dumps(clean)
        self.assertNotIn('PRIVATE', encoded); self.assertNotIn('OTHER', encoded); self.assertNotIn('old_context', encoded)
        self.assertEqual(len(clean['accounts']), 1)
        with self.assertRaises(ValueError): filtered_routing({'accounts': [selected]}, 'other')
        selected['workspace_backend_origin'] = 'https://host.docker.internal'
        with self.assertRaises(ValueError): filtered_routing({'accounts': [selected]}, 'selected')
        selected['workspace_backend_origin'] = 'https://chatgpt.com'
        selected['account_routing_override'] = 'other-account'
        with self.assertRaises(ValueError): filtered_routing({'accounts': [selected]}, 'selected')

    def test_malformed_account_collection_and_origin_are_rejected(self):
        selected = {'id':'selected','account_routing_override':'NO_CONSTRAINT'}
        for origin in [None,{},[],7,'https://[']:
            with self.subTest(origin=origin),self.assertRaises(ValueError):
                filtered_routing({'accounts':[{**selected,'workspace_backend_origin':origin}]},'selected')
        for accounts in [None,{},'invalid']:
            with self.subTest(accounts=accounts),self.assertRaises(ValueError):
                filtered_routing({'accounts':accounts},'selected')

    def test_payload_cannot_reference_old_state_or_fetch_remote_data(self):
        self.assertTrue(allowed_payload({'input': [], 'tools': [{'type': 'function', 'name': 'shell'}]}))
        self.assertTrue(allowed_payload({'previous_response_id': 'this-run'}, {'this-run'}))
        self.assertTrue(allowed_payload({'tools': [{'type': 'namespace', 'tools': [{'type': 'custom'}]}, {'type': 'tool_search', 'execution': 'client'}]}))
        for payload in [{'previous_response_id': 'old-run'}, {'conversation': 'old-chat'},
            {'tools': [{'type': 'web_search'}]}, {'tools': [{'type': 'file_search'}]},
            {'tools': [{'type': 'namespace', 'tools': [{'type': 'file_search'}]}]},
            {'tools': [{'type': 'tool_search', 'execution': 'server'}]},
            {'input': [{'type': 'item_reference', 'id': 'old-item'}]},
            {'input': [{'type': 'input_file', 'file_id': 'old-file'}]},
            {'input': [{'type': 'input_image', 'image_url': 'https://example.com/old-result.png'}]}]:
            self.assertFalse(allowed_payload(payload), payload)
        self.assertTrue(allowed_payload({'input': [{'type': 'input_image', 'image_url': 'data:image/png;base64,abcd'}]}))

    def test_public_docs_readonly_without_query(self):
        self.assertTrue(allowed_request('docs.python.org', 'GET', '/3/library/json.html'))
        self.assertFalse(allowed_request('docs.python.org', 'POST', '/3/library/json.html'))
        self.assertFalse(allowed_request('docs.python.org', 'GET', '/3/?query=old-project'))
        self.assertFalse(allowed_request('github.com', 'GET', '/ConcentricCirclesMRTT/old-results'))

    def test_current_model_and_compaction_requests_allowed(self):
        for host, method, path, ws in [('chatgpt.com', 'GET', '/backend-api/codex/models?client_version=0.162.0', False),
            ('chatgpt.com', 'POST', '/backend-api/codex/responses', False),
            ('chatgpt.com', 'GET', '/backend-api/codex/responses', True),
            ('chatgpt.com', 'POST', '/backend-api/codex/responses/compact', False),
            ('api.openai.com', 'POST', '/v1/responses', False)]:
            self.assertTrue(allowed_request(host, method, path, ws))

    def test_history_files_and_ambiguous_paths_denied(self):
        for host, method, path in [('chatgpt.com', 'GET', '/backend-api/conversations'),
            ('chatgpt.com', 'GET', '/backend-api/conversation/123'),
            ('chatgpt.com', 'GET', '/backend-api/codex/threads'),
            ('chatgpt.com', 'GET', '/backend-api/codex/responses'),
            ('chatgpt.com', 'POST', '/backend-api/codex/responses/../conversations'),
            ('chatgpt.com', 'POST', '/backend-api/codex/%72esponses'),
            ('api.openai.com', 'GET', '/v1/files'),
            ('api.openai.com', 'GET', '/v1/responses/old-id'),
            ('host.docker.internal', 'POST', '/v1/responses')]:
            with self.subTest(path=path):
                self.assertFalse(allowed_request(host, method, path))


class BoundaryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.source = self.root / 'input-source'; self.source.mkdir()
        (self.source / 'file.txt').write_text('test input')
        self.skill = self.root / 'skill-source'; self.skill.mkdir()
        (self.skill / 'SKILL.md').write_text('test skill')
        self.task = self.root / 'task.txt'; self.task.write_text('test task')

    def prepare(self):
        return blackbox.prepare(self.source, self.task, self.root / 'runs', blackbox.CAPABLE_IMAGE, self.skill)

    def test_normal_state_cannot_be_test_input(self):
        for path in [Path.home() / '.codex/memories', Path.home() / '.codex/sessions', Path.home() / '.agents/skills']:
            with self.assertRaises(ValueError): blackbox.reject_history_source(path)

    def test_model_and_fresh_history_are_explicit(self):
        first, a = self.prepare(); second, b = self.prepare()
        self.assertEqual(a['harness']['model'], blackbox.DEFAULT_MODEL)
        self.assertEqual(a['harness']['reasoningEffort'], 'xhigh')
        self.assertNotEqual(first, second)
        self.assertFalse(list((first / 'output').iterdir()))
        self.assertFalse((first / 'state/sessions').exists())

    def test_resume_output_root_link_cannot_redirect_mount(self):
        run, _ = self.prepare()
        home = run / 'state/runs/interactive/codex-home'
        (home / 'sessions').mkdir(parents=True)
        (home / 'sessions/a.jsonl').write_text('{}\n')
        (run / 'output').rmdir()
        (run / 'output').symlink_to(self.source, target_is_directory=True)
        with self.assertRaises(ValueError): blackbox.resume_existing(run, self.root / 'runs')

    @unittest.skipUnless(NODE, 'Node required')
    def test_direct_runner_rejects_changed_input_and_external_mount(self):
        run, spec = self.prepare()
        script = "import {validateSnapshots} from './capable-policy.mjs'; import {readFile} from 'node:fs/promises'; const p=process.argv[1]; await validateSnapshots(p,JSON.parse(await readFile(p,'utf8')));"
        def check():
            return subprocess.run([NODE, '--input-type=module', '-e', script, str(run / 'run-spec.json')], cwd=blackbox.ROOT, capture_output=True)
        self.assertEqual(check().returncode, 0)
        (run / 'input/file.txt').write_text('changed after approval')
        self.assertNotEqual(check().returncode, 0)
        (run / 'input/file.txt').write_text('test input')
        spec['mounts'][0]['hostPath'] = str(Path.home() / '.codex')
        (run / 'run-spec.json').write_text(json.dumps(spec))
        self.assertNotEqual(check().returncode, 0)
        spec['harness'].pop('runtimeProfile')
        (run / 'run-spec.json').write_text(json.dumps(spec))
        self.assertNotEqual(check().returncode, 0, 'Dropping the capability profile must not bypass file boundaries')
