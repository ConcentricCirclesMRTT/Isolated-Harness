"""Skill additions must preserve history, immutable snapshots and isolation."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import uuid
from unittest.mock import patch

import blackbox
import launcher


class SkillUpdateTests(unittest.TestCase):
    def setUp(self):
        latest = patch('blackbox.write_latest_output')
        latest.start()
        self.addCleanup(latest.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.inputs = self.root / 'input'
        self.inputs.mkdir()
        (self.inputs / 'data.txt').write_text('current input')
        self.task = self.root / 'task.txt'
        self.task.write_text('step one')
        self.skills = []
        for name in ('step-one', 'step-two', 'step-three'):
            skill = self.root / name
            skill.mkdir()
            (skill / 'SKILL.md').write_text(f'---\nname: {name}\ndescription: Test fixture\n---\n{name}')
            self.skills.append(skill)
        self.run, self.spec = blackbox.prepare(self.inputs, self.task, self.root / 'runs', blackbox.CAPABLE_IMAGE, self.skills[0])
        self.home = self.run / 'state/runs/interactive/codex-home'
        sessions = self.home / 'sessions/2026/11/16'
        sessions.mkdir(parents=True)
        self.sid = str(uuid.uuid4())
        self.session = sessions / f'rollout-2026-11-16T00-00-00-{self.sid}.jsonl'
        self.session.write_text(json.dumps({'type':'session_meta', 'payload':{'id':self.sid, 'source':'cli', 'timestamp':'2026-11-16T00:00:00Z'}})+'\n')
        (self.run / 'output/previous-result.txt').write_text('preserve this result')

    def add(self, paths):
        with blackbox.session_lock(self.run):
            _, spec = blackbox.resume_existing(self.run, self.run.parent)
            return blackbox.add_skills(self.run, spec, paths)

    def preserved_files(self):
        return {str(path):path.read_bytes() for root in [self.run / 'input', self.run / 'output', self.run / 'skills/target', self.home / 'sessions'] for path in root.rglob('*') if path.is_file()}

    def test_add_multiple_skills_preserves_original_data_and_future_new_tests(self):
        before = self.preserved_files()
        new_spec = self.add(self.skills[1:])
        self.assertEqual(before, self.preserved_files())
        self.assertEqual([s['id'] for s in new_spec['capabilities']['skills']], ['target','helper-1','helper-2'])
        _, validated = blackbox.resume_existing(self.run, self.run.parent)
        self.assertEqual(new_spec, validated)
        revision = next((self.run / 'skill-updates').iterdir())
        self.assertEqual(json.loads((revision / 'before-spec.json').read_text()), self.spec)
        self.assertEqual(len(json.loads((revision / 'change.json').read_text())['added']), 2)
        fresh, _ = blackbox.prepare(self.inputs, self.task, self.run.parent, blackbox.CAPABLE_IMAGE, self.skills[0])
        self.assertEqual([p.name for p in (fresh / 'skills').iterdir()], ['target'])
        self.assertEqual(list((fresh / 'output').iterdir()), [])

    def test_changed_version_keeps_both_snapshots(self):
        original = (self.run / 'skills/target/SKILL.md').read_text()
        (self.skills[0] / 'SKILL.md').write_text('new version')
        self.add([self.skills[0]])
        self.assertEqual((self.run / 'skills/target/SKILL.md').read_text(), original)
        self.assertEqual((self.run / 'skills/helper-1/SKILL.md').read_text(), 'new version')

    def test_duplicate_and_history_sources_rejected_without_mutating_run(self):
        for paths in [[self.skills[0]], [self.skills[1], self.skills[1]], [self.run / 'output'], [self.home / 'sessions']]:
            with self.subTest(paths=paths), self.assertRaises(ValueError):
                self.add(paths)
        self.assertEqual(json.loads((self.run / 'run-spec.json').read_text()), self.spec)
        linked = self.root / 'linked-skill'
        linked.symlink_to(self.skills[1], target_is_directory=True)
        with self.assertRaises(ValueError):
            self.add([linked])

    def test_failed_commit_rolls_back_and_can_retry(self):
        original_write = blackbox.write_json_atomic
        failed = False
        def fail_once(path, data):
            nonlocal failed
            if path == self.run / 'run-spec.json' and not failed:
                failed = True
                raise OSError('simulate disk write failure')
            original_write(path, data)
        with patch('blackbox.write_json_atomic', side_effect=fail_once), self.assertRaises(OSError):
            self.add([self.skills[1]])
        self.assertFalse((self.run / 'skills/helper-1').exists())
        self.assertFalse((self.run / 'pending-skill-update.json').exists())
        self.assertEqual(blackbox.resume_existing(self.run, self.run.parent)[1], self.spec)
        self.add([self.skills[1]])

    def test_interrupted_update_recovers_before_resume_validation(self):
        self.add([self.skills[1]])
        revision = next((self.run / 'skill-updates').iterdir())
        (self.run / 'pending-skill-update.json').write_text(json.dumps({'id':revision.name}))
        with blackbox.session_lock(self.run):
            blackbox.recover_skill_update(self.run)
            self.assertEqual(blackbox.resume_existing(self.run, self.run.parent)[1], self.spec)
        self.assertFalse((self.run / 'skills/helper-1').exists())

    def test_running_run_rejects_update_before_auth_or_metadata_changes(self):
        auth = self.home / 'auth.json'
        auth.write_text('credential-placeholder')
        result = self.run / 'result.json'
        result.write_text('existing result metadata')
        with blackbox.session_lock(self.run), self.assertRaisesRegex(ValueError, '仍在运行'):
            blackbox.main(['--interactive','--plan','--resume-run',str(self.run),'--runs',str(self.run.parent),'--add-skill',str(self.skills[1])])
        self.assertEqual(auth.read_text(), 'credential-placeholder')
        self.assertEqual(result.read_text(), 'existing result metadata')
        self.assertFalse((self.run / 'skill-updates').exists())

    def test_cli_multiple_skills_and_interactive_initial_prompt(self):
        raw_prompt = '  只执行我指定的 step one。\n\n保留原文与换行。  \n'
        self.task.write_text(raw_prompt)
        launched = []
        def fake_run(command, **kwargs):
            if command[0] != 'docker':
                launched.append(kwargs['env'])
                run = Path(kwargs['env']['ISOLATED_HARNESS_STATE_ROOT']).parent
                home = run / 'state/runs/interactive/codex-home'
                home.mkdir(parents=True)
                (home.parent / 'receipt.json').write_text(json.dumps({'state':'completed','exit':{'code':0}}))
            return subprocess.CompletedProcess(command, 0)
        argv = ['--interactive', '--input',str(self.inputs), '--runs',str(self.run.parent), '--task-file',str(self.task)]
        for skill in self.skills:
            argv += ['--skill',str(skill)]
        with patch('blackbox.shutil.which', return_value='/fake/bin'), patch('blackbox.subprocess.run', side_effect=fake_run), patch('blackbox.subprocess.check_output',return_value='sha256:fixture'), patch('blackbox.resolve_model_hosts', return_value={}):
            self.assertEqual(blackbox.main(argv), 0)
        self.assertEqual(launched[0]['BLACKBOX_INITIAL_PROMPT'], raw_prompt)
        run = Path(launched[0]['ISOLATED_HARNESS_STATE_ROOT']).parent
        self.assertEqual(len(json.loads((run / 'manifest.json').read_text())['skills']), 3)
        self.assertEqual((run / 'task.txt').read_text(), raw_prompt)
        self.assertEqual(json.loads((run / 'run-spec.json').read_text())['task'], raw_prompt)

    def test_blank_interactive_task_does_not_create_a_default_prompt(self):
        self.assertEqual(blackbox.main(['--interactive','--plan','--input',str(self.inputs),
                                       '--runs',str(self.run.parent),'--skill',str(self.skills[0])]), 0)
        created = next(path for path in self.run.parent.iterdir() if path != self.run)
        self.assertEqual(json.loads((created / 'run-spec.json').read_text())['task'], '')
        self.assertEqual((created / 'task.txt').read_text(), '')

    def test_unified_window_normalizes_old_output_and_rejects_history(self):
        config = {'mode':'new', 'storage':str(self.run.parent), 'inputs':[str(self.run)], 'skills':[str(self.skills[1])], 'task':'next step'}
        normalized = launcher.validate_config(config)
        self.assertEqual(normalized['inputs'], [str(self.run / 'output')])
        config['inputs'] = [str(self.run / 'state')]
        with self.assertRaises(ValueError):
            launcher.validate_config(config)

    def test_window_passes_model_choices_to_cli(self):
        for model in ('gpt-6.2-sol', 'gpt-6.2-astra', 'gpt-6.3-astra'):
            with self.subTest(model=model):
                config = launcher.validate_config({'mode':'new','storage':str(self.root/'storage'),
                    'inputs':[str(self.inputs)],'skills':[str(self.skills[1])],'task':'','model':model})
                with patch('launcher.window_config',return_value=config), patch('launcher.subprocess.run'), patch('launcher.subprocess.call',return_value=0) as call:
                    self.assertEqual(launcher.main(),0)
                args = call.call_args.args[0]
                self.assertEqual(args[args.index('--model')+1],model)
        with self.assertRaisesRegex(ValueError, '请选择列表中的模型'):
            launcher.validate_config({'mode':'new','storage':str(self.root/'storage'),'model':'unverified-model'})

    def test_window_passes_all_reasoning_levels_and_preserves_selected_configuration(self):
        for option in blackbox.EFFORT_CHOICES:
            effort = option['id']
            with self.subTest(effort=effort):
                config = launcher.validate_config({'mode':'new','storage':str(self.root/'storage'),
                    'inputs':[str(self.inputs)],'skills':[str(self.skills[1])],'task':'','reasoningEffort':effort})
                with patch('launcher.window_config',return_value=config), patch('launcher.subprocess.run'), patch('launcher.subprocess.call',return_value=0) as call:
                    self.assertEqual(launcher.main(),0)
                args = call.call_args.args[0]
                self.assertEqual(args[args.index('--reasoning-effort')+1],effort)
                run, spec = blackbox.prepare(self.inputs,self.task,self.root/'effort-runs',blackbox.CAPABLE_IMAGE,self.skills[1],effort=effort)
                self.assertEqual(spec['harness']['reasoningEffort'],effort)
                self.assertEqual(json.loads((run/'run-spec.json').read_text())['harness']['reasoningEffort'],effort)
        with self.assertRaisesRegex(ValueError, '请选择列表中的推理强度'):
            launcher.validate_config({'mode':'new','storage':str(self.root/'storage'),'reasoningEffort':'unsupported'})

    def test_resume_window_lists_main_chat_and_passes_exact_session_and_skills(self):
        child = self.session.parent / f'rollout-child-{uuid.uuid4()}.jsonl'
        child.write_text(json.dumps({'type':'session_meta','payload':{'id':str(uuid.uuid4()), 'source':{'subagent':{}}}}))
        summary = launcher.read_run_summary(self.run)
        self.assertEqual([s['id'] for s in summary['sessions']], [self.sid])
        config = launcher.validate_config({'mode':'resume','run':str(self.run),'skills':[str(self.skills[1])],'session':self.sid,'task':'执行第二步'})
        with patch('launcher.window_config',return_value=config), patch('launcher.subprocess.run'), patch('launcher.subprocess.call',return_value=0) as call:
            self.assertEqual(launcher.main(), 0)
        args = call.call_args.args[0]
        self.assertEqual(args[args.index('--resume-session')+1], self.sid)
        self.assertEqual(args[args.index('--add-skill')+1], str(self.skills[1]))
        self.assertEqual(args[args.index('--resume-prompt')+1], '执行第二步')

    def test_window_reopens_unstarted_run_with_its_existing_snapshots(self):
        run,_=blackbox.prepare(self.inputs,self.task,self.root/'pending-runs',blackbox.CAPABLE_IMAGE,self.skills[1])
        (run/'result.json').write_text(json.dumps({'status':'startup_failed','stage':'model_dns'}))
        summary=launcher.read_run_summary(run)
        self.assertTrue(summary['unstarted'])
        self.assertEqual(summary['sessions'],[])
        config=launcher.validate_config({'mode':'resume','run':str(run),'skills':[],'task':'只提交这段新任务'})
        with patch('launcher.window_config',return_value=config),patch('launcher.subprocess.run'),patch('launcher.subprocess.call',return_value=0) as call:
            self.assertEqual(launcher.main(),0)
        args=call.call_args.args[0]
        self.assertEqual(args[args.index('--resume-run')+1],str(run))
        self.assertEqual(args[args.index('--resume-prompt')+1],'只提交这段新任务')
        self.assertNotIn('--resume-session',args)

    def test_new_storage_cannot_be_nested_inside_a_saved_run(self):
        for location in [self.run, self.run / 'output', self.home]:
            with self.subTest(location=location), self.assertRaises(ValueError):
                launcher.runs_location(location)
        self.assertEqual(launcher.runs_location(self.run.parent), self.run.parent / '隔离 Skill 测试/测试记录')

    def test_summary_cannot_follow_a_link_to_another_chats_sessions(self):
        sessions = self.home / 'sessions'
        elsewhere = self.root / 'other-sessions'
        sessions.rename(elsewhere)
        sessions.symlink_to(elsewhere, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, '目录根含链接'):
            launcher.read_run_summary(self.run)

    def test_updated_skills_register_and_mount_readonly_in_js_runner(self):
        node = os.environ.get('BLACKBOX_TEST_NODE') or shutil.which('node')
        if not node:
            self.skipTest('Node required')
        self.add(self.skills[1:])
        program = """import {readFile} from 'node:fs/promises';
import {validateSnapshots, renderConfig} from './capable-policy.mjs';
const p=process.argv[1]; const spec=JSON.parse(await readFile(p));
await validateSnapshots(p,spec); console.log(renderConfig(spec));"""
        result = subprocess.run([node,'--input-type=module','-e',program,str(self.run/'run-spec.json')],cwd=blackbox.ROOT,capture_output=True,text=True,check=True)
        for skill_id in ['target','helper-1','helper-2']:
            self.assertIn(f'path = "/run/codex-home/skills/{skill_id}/SKILL.md"', result.stdout)
        self.assertIn('use_memories = false', result.stdout)
        self.assertNotIn('developer_instructions', result.stdout)
        self.assertNotIn('持续推进', result.stdout)


if __name__ == '__main__':
    unittest.main()
