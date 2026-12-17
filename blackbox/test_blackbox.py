import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import blackbox


class BlackboxTests(unittest.TestCase):
    def setUp(self):
        latest = patch('blackbox.write_latest_output')
        latest.start()
        self.addCleanup(latest.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.source = self.root / 'source'
        self.source.mkdir()
        (self.source / 'data.txt').write_text('original')
        self.task = self.root / 'task.txt'
        self.task.write_text('生成 result.txt')
        self.runs = self.root / 'runs'
        self.skill = self.root / 'test-skill'
        self.skill.mkdir()
        (self.skill / 'SKILL.md').write_text('Test skill')

    def prepare(self):
        return blackbox.prepare(self.source, self.task, self.runs, 'codex-cli:local', self.skill)

    def test_custom_state_and_nested_records_cannot_become_input(self):
        state = self.source / 'private-login'
        state.mkdir()
        with patch.dict('os.environ', CODEX_HOME=str(state)):
            with self.assertRaises(ValueError):
                self.prepare()
        (state / 'manifest.json').write_text('{}')
        (state / 'run-spec.json').write_text('{}')
        with self.assertRaises(ValueError):
            self.prepare()

    def test_login_file_rejected_even_in_skill(self):
        (self.skill / 'auth.json').write_text('{}')
        with self.assertRaises(ValueError):
            self.prepare()

    def test_multiple_chunk_digest(self):
        import hashlib
        data = b'synthetic' * 250000
        file = self.source / 'large.dat'
        file.write_bytes(data)
        self.assertEqual(blackbox.file_sha256(file), hashlib.sha256(data).hexdigest())

    def test_fresh_and_explicit_boundary(self):
        first, spec = self.prepare()
        second, _ = self.prepare()
        self.assertNotEqual(first, second)
        self.assertNotIn('chat', spec)
        self.assertEqual([m['mode'] for m in spec['mounts']], ['ro', 'rw'])
        self.assertEqual([s['id'] for s in spec['capabilities']['skills']], ['target'])
        self.assertEqual(spec['isolation']['profile'], 'offline')
        self.assertFalse(any(spec['capabilities']['inherit'].values()))
        self.assertEqual(list((first / 'output').iterdir()), [])
        (self.source / 'data.txt').write_text('changed')
        self.assertEqual((first / 'input/data.txt').read_text(), 'original')

    def test_overlapping_state_rejected(self):
        with self.assertRaises(ValueError):
            blackbox.prepare(self.source, self.task, self.source / 'runs', 'image', self.skill)

    def test_symlink_rejected(self):
        (self.source / 'link').symlink_to(self.task)
        with self.assertRaises(ValueError):
            self.prepare()

    def test_empty_task_rejected(self):
        self.task.write_text(' ')
        with self.assertRaises(ValueError):
            self.prepare()

    def test_helper_whitelist_and_no_sibling_copy(self):
        helper = self.root / 'pdf'
        helper.mkdir()
        (helper / 'SKILL.md').write_text('PDF reader')
        (self.root / 'correct-answer.txt').write_text('secret answer')
        run, spec = blackbox.prepare(self.source, self.task, self.runs, 'image', self.skill, [helper])
        self.assertEqual([s['id'] for s in spec['capabilities']['skills']], ['target', 'helper-1'])
        self.assertEqual((run / 'skills/helper-1/SKILL.md').read_text(), 'PDF reader')
        self.assertFalse(list(run.rglob('correct-answer.txt')))
        manifest = json.loads((run / 'manifest.json').read_text())
        self.assertEqual(len(manifest['skills'][0]['files'][0]['sha256']), 64)

    def test_skill_symlink_rejected(self):
        (self.skill / 'answers').symlink_to(self.source, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.prepare()

    def test_changing_skill_creates_new_snapshot(self):
        first, _ = self.prepare()
        (self.skill / 'SKILL.md').write_text('New version')
        second, _ = self.prepare()
        self.assertEqual((first / 'skills/target/SKILL.md').read_text(), 'Test skill')
        self.assertEqual((second / 'skills/target/SKILL.md').read_text(), 'New version')

    def test_resume_validation_checks_snapshots_without_mutating_auth(self):
        run, spec = self.prepare()
        home = run / 'state/runs/interactive/codex-home'
        (home / 'sessions').mkdir(parents=True)
        (home / 'sessions/session.jsonl').write_text('{}\n')
        (home / 'auth.json').write_text('stale credential')
        resumed, restored_spec = blackbox.resume_existing(run, self.runs)
        self.assertEqual(resumed, run)
        self.assertEqual(restored_spec, spec)
        self.assertEqual((home / 'auth.json').read_text(), 'stale credential')
        with blackbox.session_lock(run):
            with self.assertRaises(ValueError):
                with blackbox.session_lock(run):
                    pass
        (run / 'input/data.txt').write_text('modified snapshot')
        with self.assertRaisesRegex(ValueError, '快照与 manifest 不一致'):
            blackbox.resume_existing(run, self.runs)

    def test_resume_allows_only_codex_transient_tmp_links(self):
        run, _ = self.prepare()
        home = run / 'state/runs/interactive/codex-home'
        (home / 'sessions').mkdir(parents=True)
        (home / 'sessions/session.jsonl').write_text('{}\n')
        tmp = home / 'tmp/arg0/codex-runtime'
        tmp.mkdir(parents=True)
        (tmp / 'codex-linux-sandbox').symlink_to(self.task)
        blackbox.resume_existing(run, self.runs)
        (home / 'unexpected-link').symlink_to(self.task)
        with self.assertRaisesRegex(ValueError, '符号链接或特殊文件'):
            blackbox.resume_existing(run, self.runs)

    def test_resume_rebases_a_moved_record_and_its_helper_without_replaying(self):
        helper = self.root / 'helper'
        helper.mkdir()
        (helper / 'SKILL.md').write_text('second Skill')
        old, spec = blackbox.prepare(self.source, self.task, self.runs, 'codex-cli:local', self.skill, [helper])
        (old / 'result.json').write_text(json.dumps({'runDirectory': str(old), 'status': 'completed'}))
        session = 'state/runs/interactive/codex-home/sessions/saved.jsonl'
        (old / session).parent.mkdir(parents=True)
        (old / session).write_text('existing history')
        (old / 'output/model.txt').write_text('existing model')
        destination = self.root.resolve() / 'other storage'
        destination.mkdir()
        run = old.rename(destination / '示例A-单线图')
        # Only the selected copy may supply inputs, even if the old path is reused.
        (old / 'input').mkdir(parents=True)
        (old / 'input/data.txt').write_text('unrelated')
        for name in ['示例A-单线图', '示例A-再改名']:
            if run.name != name:
                run = run.rename(destination / name)
            self.assertEqual(blackbox.main(['--plan', '--interactive', '--resume-run', str(run),
                                            '--runs', str(destination)]), 0)
            restored = json.loads((run / 'run-spec.json').read_text())
            self.assertEqual(restored['mounts'], blackbox.run_mounts(run))
            self.assertEqual(restored['capabilities']['skills'], blackbox.snapshot_skills(run, ['target', 'helper-1']))
            self.assertEqual(restored['harness'], spec['harness'])
            self.assertEqual((run / session).read_text(), 'existing history')
            self.assertEqual((run / 'output/model.txt').read_text(), 'existing model')
            self.assertEqual((run / 'input/data.txt').read_text(), 'original')

    def test_relocation_rejects_changed_permissions_and_foreign_skill(self):
        old, spec = self.prepare()
        (old / 'result.json').write_text(json.dumps({'runDirectory': str(old)}))
        sessions = old / 'state/runs/interactive/codex-home/sessions'
        sessions.mkdir(parents=True)
        (sessions / 'saved.jsonl').write_text('{}')
        run = old.rename(self.runs / '改名')
        for section in ('mounts', 'skills', 'inherit'):
            modified = json.loads(json.dumps(spec))
            if section == 'mounts':
                modified['mounts'][0]['mode'] = 'rw'
            elif section == 'skills':
                modified['capabilities']['skills'][0]['source'] = str(self.skill)
            else:
                modified['capabilities']['inherit']['skills'] = True
            data = json.dumps(modified)
            (run / 'run-spec.json').write_text(data)
            with self.subTest(section=section), self.assertRaises(ValueError):
                blackbox.resume_existing(run, self.runs)
            self.assertEqual((run / 'run-spec.json').read_text(), data)

    def test_main_resumes_without_recopying_inputs_or_skills(self):
        run, spec = self.prepare()
        spec['harness']['model'] = 'gpt-6.1-sol'
        (run / 'run-spec.json').write_text(json.dumps(spec))
        home = run / 'state/runs/interactive/codex-home'
        (home / 'sessions').mkdir(parents=True)
        (home / 'sessions/session.jsonl').write_text('{}\n')
        input_before = (run / 'input/data.txt').read_text()
        skill_before = (run / 'skills/target/SKILL.md').read_text()
        launched = []

        def fake_run(command, **kwargs):
            if command[0] == 'docker':
                return subprocess.CompletedProcess(command, 0)
            launched.extend(command)
            receipt = run / 'state/runs/interactive/receipt.json'
            receipt.write_text(json.dumps({'state': 'completed', 'exit': {'code': 0}}))
            return subprocess.CompletedProcess(command, 0)

        argv = ['--interactive', '--resume-run', str(run), '--runs', str(self.runs),
                '--image', 'codex-cli:local', '--node', 'node']
        with patch('blackbox.shutil.which', return_value='/fake/bin'), \
             patch('blackbox.subprocess.run', side_effect=fake_run), \
             patch('blackbox.resolve_model_hosts', return_value={}):
            self.assertEqual(blackbox.main(argv), 0)
        self.assertIn('--resume', launched)
        self.assertEqual((run / 'input/data.txt').read_text(), input_before)
        self.assertEqual((run / 'skills/target/SKILL.md').read_text(), skill_before)
        self.assertTrue((home / 'sessions/session.jsonl').is_file())
        restored = json.loads((run / 'run-spec.json').read_text())
        self.assertEqual(restored['harness']['model'], 'gpt-6.1-sol')
        self.assertEqual(restored['harness']['image'], 'codex-cli:local')

    def invoke(self, state):
        def fake_run(command, **kwargs):
            if command[0] == 'docker':
                return subprocess.CompletedProcess(command, 0)
            directory = Path(kwargs['env']['ISOLATED_HARNESS_STATE_ROOT']) / 'runs/mock'
            (directory / 'codex-home').mkdir(parents=True)
            (directory / 'codex-home/auth.json').write_text('fake-test-credential')
            if state == 'exception':
                raise OSError('simulated spawn failure')
            (directory / 'receipt.json').write_text(json.dumps({'state': state, 'exit': {'code': 0 if state == 'completed' else 7}}))
            return subprocess.CompletedProcess(command, 0)
        with patch('blackbox.shutil.which', return_value='/fake/bin'), patch('blackbox.subprocess.run', side_effect=fake_run), patch('blackbox.subprocess.check_output', return_value='sha256:test-image\n'), patch('blackbox.resolve_model_hosts', return_value={}):
            return blackbox.main(['--input', str(self.source), '--task-file', str(self.task), '--runs', str(self.runs), '--skill', str(self.skill)])

    def test_container_failure_overrides_zero_cli_exit(self):
        self.assertEqual(self.invoke('failed'), 1)
        self.assertEqual(list(self.runs.glob('*/state/runs/*/codex-home')), [])

    def test_success_and_cleanup(self):
        self.assertEqual(self.invoke('completed'), 0)
        self.assertEqual(list(self.runs.glob('*/state/runs/*/codex-home')), [])

    def test_spawn_failure_cleanup(self):
        with self.assertRaises(OSError):
            self.invoke('exception')
        self.assertEqual(list(self.runs.glob('*/state/runs/*/codex-home')), [])

    def test_dns_failure_preserves_prepared_run_and_retries_without_recopying(self):
        launched=[]
        def fake_run(command,**kwargs):
            if command[0]!='docker':
                launched.append((command,kwargs['env']))
                state=Path(kwargs['env']['ISOLATED_HARNESS_STATE_ROOT'])
                home=state/'runs/interactive/codex-home'
                (home/'sessions').mkdir(parents=True,exist_ok=True)
                (home/'sessions/session.jsonl').write_text('{}\n')
                (home.parent/'receipt.json').write_text(json.dumps({'state':'completed','exit':{'code':0}}))
            return subprocess.CompletedProcess(command,0)
        argv=['--interactive','--input',str(self.source),'--skill',str(self.skill),
              '--task-file',str(self.task),'--runs',str(self.runs)]
        with patch('blackbox.shutil.which',return_value='/fake/bin'), patch('blackbox.subprocess.run',side_effect=fake_run), patch('blackbox.subprocess.check_output',return_value='sha256:fixture'), patch('blackbox.resolve_model_hosts',side_effect=[ValueError('DNS unavailable'),{},{}]):
            with self.assertRaisesRegex(ValueError,'DNS unavailable'):
                blackbox.main(argv)
            self.assertEqual(launched,[])
            run=next(self.runs.iterdir())
            metadata=json.loads((run/'result.json').read_text())
            self.assertEqual(metadata['status'],'startup_failed')
            self.assertEqual(metadata['stage'],'model_dns')
            self.assertTrue(blackbox.is_unstarted_run(run))
            before={name:(run/name).read_bytes() for name in ['manifest.json','run-spec.json','input/data.txt','skills/target/SKILL.md','task.txt']}
            resume=['--interactive','--resume-run',str(run),'--runs',str(self.runs)]
            self.assertEqual(blackbox.main(resume),0)
            self.assertNotIn('--resume',launched[0][0])
            self.assertEqual(launched[0][1]['BLACKBOX_INITIAL_PROMPT'],self.task.read_text())
            for name,data in before.items():self.assertEqual((run/name).read_bytes(),data)
            self.assertFalse(blackbox.is_unstarted_run(run))
            self.assertEqual(blackbox.main(resume),0)
            self.assertIn('--resume',launched[1][0])
            self.assertNotIn('BLACKBOX_INITIAL_PROMPT',launched[1][1])

    def test_unstarted_run_cannot_replay_existing_outputs_or_runner_state(self):
        run,_=self.prepare()
        (run/'result.json').write_text(json.dumps({'status':'planned'}))
        self.assertTrue(blackbox.is_unstarted_run(run))
        output=run/'output/existing-result.txt';output.write_text('keep this')
        self.assertFalse(blackbox.is_unstarted_run(run))
        output.unlink()
        (run/'state/runs').mkdir()
        self.assertFalse(blackbox.is_unstarted_run(run))

    def test_explicit_account_preflight_failure_is_retryable_only_without_history(self):
        run,_=self.prepare()
        (run/'result.json').write_text(json.dumps({'status':'failed'}))
        home=run/'state/runs/interactive/codex-home';home.mkdir(parents=True)
        receipt=home.parent/'receipt.json'
        receipt.write_text(json.dumps({'state':'failed','exit':{'code':79},'startupFailure':'account_route'}))
        self.assertTrue(blackbox.is_unstarted_run(run))
        self.assertEqual(blackbox.resume_existing(run,self.runs,allow_unstarted=True)[0],run)
        (home/'sessions').mkdir();(home/'sessions/session.jsonl').write_text('{}\n')
        self.assertFalse(blackbox.is_unstarted_run(run))
        (home/'sessions/session.jsonl').unlink()
        receipt.write_text(json.dumps({'state':'failed','exit':{'code':1}}))
        self.assertFalse(blackbox.is_unstarted_run(run))


if __name__ == '__main__':
    unittest.main()
