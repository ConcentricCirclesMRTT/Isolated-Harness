"""Exercise the real JS orchestration against a fake Docker executable."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import blackbox

NODE = os.environ.get('BLACKBOX_TEST_NODE') or shutil.which('node')


@unittest.skipUnless(NODE, 'Set BLACKBOX_TEST_NODE to a Node.js 20+ executable')
class RunnerTests(unittest.TestCase):
    def test_real_runner_keeps_agent_offline_and_skills_readonly(self):
        self.check_policy(False)

    def test_interactive_runner_uses_same_isolation(self):
        self.check_policy(True)

    def test_capable_auto_run_preserves_boundary(self):
        self.check_policy(False, True)

    def test_capable_interactive_run_registers_container_only_tools(self):
        self.check_policy(True, True)

    def test_selected_reasoning_reaches_codex_config_with_same_isolation(self):
        self.check_policy(True, True, effort='medium')

    def test_account_preflight_failure_reopens_same_home_before_any_saved_session(self):
        self.check_policy(True, True, retry_preflight=True)

    def check_policy(self, interactive, capable=False, effort=blackbox.DEFAULT_EFFORT, retry_preflight=False):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, skill, auth, binary = [root / n for n in ('input', 'skill', 'auth', 'bin')]
            for p in (source, skill, auth, binary):
                p.mkdir()
            (skill / 'SKILL.md').write_text('test fixture')
            (auth / 'auth.json').write_text('{}')
            task = root / 'task.txt'
            task.write_text('test only')
            image = blackbox.CAPABLE_IMAGE if capable else 'blackbox-agent:local'
            run, spec = blackbox.prepare(source, task, root / 'runs', image, skill, effort=effort)
            commands = root / 'commands.jsonl'
            fake = binary / 'docker'
            fake.write_text(f'#!{sys.executable}\n' + '''import json,os,sys,time
with open(os.environ['TEST_DOCKER_LOG'],'a') as f: f.write(json.dumps(sys.argv[1:])+'\\n')
if sys.argv[1]=='ps' and os.environ.get('TEST_OLD_OWNER'):
 print('blackbox-fixture-agent')
 sys.exit(0)
if any(image in sys.argv for image in ['blackbox-agent:local', 'isolated-harness-blackbox:agent-0.177.3']):
 destination=',dst=/run/blackbox-state' if '--interactive' in sys.argv else ',dst=/run/codex-home'
 home_mount=next(arg for arg in sys.argv if arg.startswith('type=bind,src=') and arg.endswith(destination))
 home=home_mount[len('type=bind,src='):-len(destination)]
 if '--interactive' in sys.argv:
  auth_mount=next(arg for arg in sys.argv if arg.startswith('type=bind,src=') and arg.endswith(',dst=/run/codex-home'))
  projected=auth_mount[len('type=bind,src='):-len(',dst=/run/codex-home')]
  assert os.path.getsize(os.path.join(projected,'auth.json'))>0
  assert not os.path.islink(os.path.join(projected,'auth.json'))
  assert os.readlink(os.path.join(projected,'sessions'))=='/run/blackbox-state/sessions'
  assert 'CODEX_SQLITE_HOME=/run/blackbox-state' in sys.argv
  assert not any(',dst=/run/codex-home/auth.json' in a for a in sys.argv)
  if os.environ.get('TEST_PREFLIGHT_FAIL_ONCE') and not os.path.exists(os.environ['TEST_DOCKER_LOG']+'.once'):
   open(os.environ['TEST_DOCKER_LOG']+'.once','w').close()
   sys.exit(79)
 os.makedirs(os.path.join(home,'sessions'),exist_ok=True)
 with open(os.path.join(home,'sessions','fixture.jsonl'),'a') as session: session.write('{}\\n')
 print(json.dumps({'type':'thread.started','thread_id':'fixture'}),flush=True)
 time.sleep(.05)
''')
            fake.chmod(0o755)
            env = dict(os.environ, PATH=str(binary) + os.pathsep + os.environ.get('PATH', ''),
                       CODEX_HOME=str(auth), ISOLATED_HARNESS_STATE_ROOT=str(run / 'state'),
                       TEST_DOCKER_LOG=str(commands))
            initial_prompt = '使用当前 Skill\n任务包含 $()、反引号和中文。'
            if interactive:
                env['BLACKBOX_INITIAL_PROMPT'] = initial_prompt
            command = [NODE, str(blackbox.ROOT / 'runner.mjs'), str(run / 'run-spec.json')]
            if interactive:
                command.append('--interactive')
            if retry_preflight:
                first = subprocess.run(command,env=dict(env,TEST_PREFLIGHT_FAIL_ONCE='1'),capture_output=True,text=True,timeout=30)
                self.assertEqual(first.returncode,1,first.stderr)
                failed = json.loads((run/'state/runs/interactive/receipt.json').read_text())
                self.assertEqual(failed['startupFailure'],'account_route')
                self.assertEqual(failed['exit']['code'],79)
                self.assertFalse(list((run/'state/runs/interactive/codex-home/sessions').glob('**/*.jsonl')))
            result = subprocess.run(command,
                                    env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            calls = [json.loads(line) for line in commands.read_text().splitlines()]
            agent = next(call for call in calls if image in call)
            if interactive:
                label = f'mrtt.blackbox.interactive-run={run.stat().st_dev}.{run.stat().st_ino}'
                self.assertIn(label, agent)
                self.assertIn(['ps', '--filter', 'label='+label, '--format', '{{.Names}}'], calls)
                blocked = subprocess.run(command, env=dict(env, TEST_OLD_OWNER='1'),
                                         capture_output=True, text=True, timeout=30)
                self.assertNotEqual(blocked.returncode, 0)
                self.assertIn('原对话的容器仍在占用', blocked.stderr)
                later = [json.loads(line) for line in commands.read_text().splitlines()][len(calls):]
                self.assertEqual(later, [['ps', '--filter', 'label='+label, '--format', '{{.Names}}']])
            self.assertEqual(agent[agent.index('--network') + 1], 'none')
            if interactive:
                self.assertIn('--tty', agent)
                self.assertIn('--interactive', agent)
                self.assertIn('--no-daemon', agent)
                auth_mount=next(arg for arg in agent if arg.startswith('type=bind,src=') and arg.endswith(',dst=/run/codex-home'))
                auth_source=Path(auth_mount[len('type=bind,src='):-len(',dst=/run/codex-home')])
                self.assertNotIn(run,auth_source.parents)
                self.assertFalse(auth_source.exists())
                guard=agent[agent.index('blackbox-auth-check')-1]
                empty_home=root/'empty-home'
                empty_home.mkdir()
                (empty_home/'auth.json').write_text('')
                guarded=subprocess.run(['sh','-c',guard,'guard-test','touch',str(empty_home/'unexpected-login')],env=dict(os.environ,CODEX_HOME=str(empty_home)),text=True,capture_output=True)
                self.assertEqual(guarded.returncode,78)
                self.assertIn('BLACKBOX_AUTH_EMPTY',guarded.stderr)
                self.assertFalse((empty_home/'unexpected-login').exists())
                (empty_home/'auth.json').write_text('{}')
                fake_codex=binary/'codex'
                fake_codex.write_text('#!/bin/sh\nexit 0\n');fake_codex.chmod(0o755)
                preflight_failure=subprocess.run(['sh','-c',guard,'guard-test','raise SystemExit(79)',
                    'touch',str(empty_home/'unexpected-task')],env=dict(env,CODEX_HOME=str(empty_home)),
                    text=True,capture_output=True)
                self.assertEqual(preflight_failure.returncode,79)
                self.assertFalse((empty_home/'unexpected-task').exists())
                self.assertNotIn('exec', agent)
                self.assertNotIn('resume', agent)
                self.assertEqual(agent[-2:], ['--', initial_prompt])
            else:
                self.assertIn('--ephemeral', agent)
            self.assertIn('--cap-drop=ALL', agent)
            self.assertIn('--read-only', agent)
            self.assertTrue(any('dst=/run/codex-home/skills/target,readonly' in arg for arg in agent))
            self.assertTrue(any('dst=/input,readonly' in arg for arg in agent))
            self.assertIn('VISUAL=nano', agent)
            self.assertIn('EDITOR=nano', agent)
            self.assertIn('HTTPS_PROXY=http://127.0.0.1:18080', agent)
            self.assertIn('SSL_CERT_FILE=/gateway/ca.pem', agent)
            self.assertEqual(sum(arg.startswith('/tmp:') for arg in agent), 1)
            self.assertFalse(any('dst=/Users' in arg or 'dst=/host' in arg or 'docker.sock' in arg for arg in agent))
            self.assertFalse(any('host.docker.internal' in arg for arg in agent))
            if capable:
                self.assertTrue(any(arg.startswith('type=volume,') and arg.endswith('dst=/run/codex-home/.agents/skills,readonly') for arg in agent))
            self.assertFalse((run / 'state/capability-cache').exists())
            self.assertEqual(list(run.rglob('SKILL.md')), [run / 'skills/target/SKILL.md'])
            home = run / 'state/runs/interactive/codex-home'
            if interactive:
                if capable:
                    self.assertTrue((home / '.agents/skills').is_dir())
                    config = (home / 'config.toml').read_text()
                    self.assertIn(f'model = {json.dumps(blackbox.DEFAULT_MODEL)}', config)
                    self.assertIn(f'model_reasoning_effort = {json.dumps(effort)}', config)
                    self.assertIn('cli_auth_credentials_store = "file"', config)
                    self.assertIn('[mcp_servers.codex_app]', config)
                    self.assertIn('env = { HTTPS_PROXY = "http://127.0.0.1:18080"', config)
                    self.assertIn('/opt/blackbox/skills/pdf/SKILL.md', config)
                    self.assertIn('use_memories = false', config)
                    self.assertIn('generate_memories = false', config)
                    self.assertIn('[analytics]\nenabled = false\n', config)
                    self.assertIn('[feedback]\nenabled = false\n', config)
                    self.assertIn('[otel]\nexporter = "none"\nmetrics_exporter = "none"\ntrace_exporter = "none"\nlog_user_prompt = false\n', config)
                self.assertTrue((home / 'sessions/fixture.jsonl').is_file())
                self.assertEqual((home / 'auth.json').read_text(), '')
                self.assertFalse(list((run / 'state/credential-projections').glob('**/auth.json')))
            else:
                self.assertFalse(list((run / 'state/runs').glob('*/codex-home')))
            self.assertTrue(any(call[:2] == ['volume', 'rm'] for call in calls))

    def test_interactive_resume_uses_saved_session_and_separate_auth(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, skill, auth, binary = [root / n for n in ('input', 'skill', 'auth', 'bin')]
            for p in (source, skill, auth, binary):
                p.mkdir()
            (skill / 'SKILL.md').write_text('test fixture')
            (auth / 'auth.json').write_text('{}')
            task = root / 'task.txt'
            task.write_text('test only')
            run, _ = blackbox.prepare(source, task, root / 'runs', 'blackbox-agent:local', skill)
            commands = root / 'commands.jsonl'
            fake = binary / 'docker'
            fake.write_text(f'#!{sys.executable}\n' + '''import json,os,sys,time
with open(os.environ['TEST_DOCKER_LOG'],'a') as f: f.write(json.dumps(sys.argv[1:])+'\\n')
if 'blackbox-agent:local' in sys.argv:
 destination=',dst=/run/blackbox-state' if '--interactive' in sys.argv else ',dst=/run/codex-home'
 home_mount=next(arg for arg in sys.argv if arg.startswith('type=bind,src=') and arg.endswith(destination))
 home=home_mount[len('type=bind,src='):-len(destination)]
 os.makedirs(os.path.join(home,'sessions'),exist_ok=True)
 with open(os.path.join(home,'sessions','fixture.jsonl'),'a') as session: session.write('{}\\n')
 time.sleep(.02)
''')
            fake.chmod(0o755)
            env = dict(os.environ, PATH=str(binary) + os.pathsep + os.environ.get('PATH', ''),
                       CODEX_HOME=str(auth), ISOLATED_HARNESS_STATE_ROOT=str(run / 'state'),
                       TEST_DOCKER_LOG=str(commands))
            base = [NODE, str(blackbox.ROOT / 'runner.mjs'), str(run / 'run-spec.json')]
            first = subprocess.run(base + ['--interactive'], env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(first.returncode, 0, first.stderr)
            transient = run / 'state/runs/interactive/codex-home/tmp/arg0/codex-runtime'
            transient.mkdir(parents=True)
            (transient / 'codex-linux-sandbox').symlink_to(task)
            next_skill = root / 'next-skill'
            next_skill.mkdir()
            (next_skill / 'SKILL.md').write_text('next-step fixture')
            with blackbox.session_lock(run):
                _, saved_spec = blackbox.resume_existing(run, run.parent)
                blackbox.add_skills(run, saved_spec, [next_skill])
            session_id = '00000000-0000-4000-8000-000000000002'
            prompt = '从本轮已有成果继续'
            resume_env = dict(env, BLACKBOX_RESUME_SESSION=session_id, BLACKBOX_RESUME_PROMPT=prompt)
            second = subprocess.run(base + ['--interactive', '--resume'], env=resume_env, capture_output=True, text=True, timeout=30)
            self.assertEqual(second.returncode, 0, second.stderr)
            calls = [json.loads(line) for line in commands.read_text().splitlines()]
            agent_calls = [call for call in calls if 'blackbox-agent:local' in call]
            self.assertEqual(len(agent_calls), 2)
            self.assertIn('resume', agent_calls[1])
            self.assertEqual(agent_calls[1][-3:], ['--', session_id, prompt])
            self.assertIn('--no-daemon', agent_calls[1])
            self.assertIn('VISUAL=nano', agent_calls[1])
            self.assertTrue(any('dst=/run/codex-home/skills/helper-1,readonly' in arg for arg in agent_calls[1]))
            config = (run / 'state/runs/interactive/codex-home/config.toml').read_text()
            self.assertIn('/run/codex-home/skills/helper-1/SKILL.md', config)
            self.assertTrue((run / 'state/runs/interactive/codex-home/skills/helper-1').is_dir())
            for agent_call in agent_calls:
                auth_mount=next(arg for arg in agent_call if arg.startswith('type=bind,src=') and arg.endswith(',dst=/run/codex-home'))
                auth_source=Path(auth_mount[len('type=bind,src='):-len(',dst=/run/codex-home')])
                self.assertNotIn(run,auth_source.parents)
                self.assertFalse(auth_source.exists())
            self.assertTrue((run / 'state/runs/interactive/codex-home/sessions/fixture.jsonl').is_file())
            self.assertFalse((run / 'state/runs/interactive/codex-home/tmp').exists())
            self.assertEqual((run / 'state/runs/interactive/codex-home/auth.json').read_text(), '')
            self.assertFalse(list((run / 'state/credential-projections').glob('**/auth.json')))
