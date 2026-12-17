import { removeTemporaryHome } from '../src/run.mjs';
import { copyFile, lstat, mkdir, mkdtemp, rm, rename, symlink, writeFile, readFile, readdir } from 'node:fs/promises';
import { existsSync } from 'node:fs';
import { randomUUID } from 'node:crypto';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { materializeHostCodexLogin } from '../src/credentials/hostCodex.mjs';
import { planMounts } from '../src/mounts.mjs';
import { resolveCapabilities } from '../src/capabilities.mjs';
import { buildCodexContainerPlan } from '../src/adapters/codex.mjs';

const savedRoot = '/run/blackbox-state';
const sessionDirectories = ['sessions', 'archived_sessions', 'shell_snapshots', 'thread-writer-locks',
  'tui-thread-reference-capabilities', 'log', 'memories'];
const sessionFiles = ['config.toml', 'history.jsonl', 'installation_id', 'models_cache.json',
  'session_index.jsonl', 'session_index.jsonl.lock', '.sandbox_migration'];

async function projectSessionState(home, liveHome) {
  // The login is a regular file in a private native directory. Session data
  // goes straight to this run's storage, including while Codex is running.
  for (const name of sessionDirectories) await mkdir(join(home, name), { recursive: true, mode: 0o700 });
  const names = new Set([...sessionDirectories, ...sessionFiles]);
  for (const entry of await readdir(home, { withFileTypes: true })) {
    if (entry.name === 'auth.json' || entry.name === 'tmp' || entry.name === 'skills' ||
        entry.name === '.agents' || entry.name.startsWith('._') || entry.isSymbolicLink()) continue;
    if (entry.isDirectory() || entry.isFile()) names.add(entry.name);
  }
  for (const name of names) await symlink(join(savedRoot, name), join(liveHome, name));
}

async function saveReplacedMetadata(home, liveHome) {
  // Append-only files write through the links above. Some Codex versions use
  // atomic rename for metadata and replace a link in the private directory.
  for (const name of sessionFiles) {
    const source = join(liveHome, name);
    if (!(await lstat(source).catch(error => { if (error.code !== 'ENOENT') throw error; }))?.isFile()) continue;
    const target = join(home, name), temporary = join(home, `.blackbox-${randomUUID()}.tmp`);
    try {
      await copyFile(source, temporary);
      await rename(temporary, target);
    } finally { await rm(temporary, { force: true }); }
  }
}

async function hasSavedSessions(directory) {
  if (!existsSync(directory)) return false;
  for (const entry of await readdir(directory, { withFileTypes: true })) {
    if (entry.isSymbolicLink()) return true;
    if (entry.isFile() && entry.name.endsWith('.jsonl')) return true;
    if (entry.isDirectory() && await hasSavedSessions(join(directory, entry.name))) return true;
  }
  return false;
}

export async function interactiveRun(spec, { stateRoot, spawnProcess, resume = false, credentialProjectionRoot }) {
  const directory = join(stateRoot, 'runs', 'interactive');
  const home = join(directory, 'codex-home');
  const projectionRoot = credentialProjectionRoot ?? await mkdtemp(join(tmpdir(), 'blackbox-auth-'));
  const authHome = join(projectionRoot, 'codex-home');
  const receiptPath = join(directory, 'receipt.json');
  await mkdir(directory, { recursive: true, mode: 0o700 });
  const receipt = { version: 'v1', state: 'starting', mode: 'interactive', exit: null };
  try {
    // A force-quit may have bypassed normal cleanup. This test owns this state
    // root, and the Python wrapper has acquired its per-test session lock.
    await rm(join(stateRoot, 'credential-projections'), { recursive: true, force: true });
    const mounts = await planMounts(spec.mounts, { runnerStateRoot: stateRoot });
    const capabilities = await resolveCapabilities(spec.capabilities);
    if (resume && !existsSync(join(home, 'sessions'))) throw new Error('No saved Codex sessions exist for this test.');
    let retryPreparedHome = false;
    if (!resume && existsSync(home)) {
      const previous = JSON.parse(await readFile(receiptPath, 'utf8'));
      const expected = { auth_mount: 78, account_route: 79 };
      retryPreparedHome = Object.hasOwn(expected, previous.startupFailure)
        && previous.exit?.code === expected[previous.startupFailure]
        && !await hasSavedSessions(join(home, 'sessions'));
      if (!retryPreparedHome) throw new Error('A Codex session already exists for this test; use --resume-run.');
    }
    if (resume) await rm(join(home, 'tmp'), { recursive: true, force: true });
    await mkdir(home, { recursive: true, mode: 0o700 });
    // Docker mounts the built-in skill volume inside this bind-mounted home.
    // Create the nested mount point on the host first: some Docker Desktop
    // runtimes fail while trying to create it inside the bind mount.
    await mkdir(join(home, '.agents', 'skills'), { recursive: true, mode: 0o700 });
    for (const skill of capabilities.skills) {
      await mkdir(join(home, 'skills', skill.id), { recursive: true, mode: 0o700 });
    }
    await materializeHostCodexLogin({ sessionCodexHome: authHome });
    // The runner mounts the validated snapshots read-only. Keep only mount points here.
    await projectSessionState(home, authHome);
    await mkdir(join(authHome, '.agents', 'skills'), { recursive: true });
    for (const skill of capabilities.skills) await mkdir(join(authHome, 'skills', skill.id), { recursive: true });
    const plan = buildCodexContainerPlan({ image: spec.harness.image, mounts,
      workingDirectory: '/output', sessionCodexHome: authHome, profile: 'offline',
      user: `${process.getuid()}:${process.getgid()}` });
    const index = plan.dockerArgs.lastIndexOf(spec.harness.image);
    const codexArgs = resume
      ? ['codex', 'resume', '--cd', '/output', '--dangerously-bypass-approvals-and-sandbox', '--no-alt-screen', '--no-daemon']
      : ['codex', '--cd', '/output', '--dangerously-bypass-approvals-and-sandbox', '--no-alt-screen', '--no-daemon'];
    if (resume && process.env.BLACKBOX_RESUME_SESSION) {
      codexArgs.push('--', process.env.BLACKBOX_RESUME_SESSION);
      if (process.env.BLACKBOX_RESUME_PROMPT) codexArgs.push(process.env.BLACKBOX_RESUME_PROMPT);
    } else if (!resume && process.env.BLACKBOX_INITIAL_PROMPT) {
      codexArgs.push('--', process.env.BLACKBOX_INITIAL_PROMPT);
    }
    // Catch an unavailable login before the isolated CLI opens its sign-in UI.
    const authGuard = 'if ! test -s "$CODEX_HOME/auth.json" || ! codex login status >/dev/null 2>&1; then '
      + 'echo "BLACKBOX_AUTH_EMPTY: 容器未读到临时登录文件，请关闭窗口后重新打开黑盒。" >&2; exit 78; fi; '
      + 'python3 -c "$1"; account_check_exit=$?; shift; '
      + 'if [ "$account_check_exit" -ne 0 ]; then exit "$account_check_exit"; fi; exec "$@"';
    const preflightCode = await readFile(new URL('./account_preflight.py', import.meta.url), 'utf8');
    plan.dockerArgs.splice(index + 1, Infinity, 'sh', '-c', authGuard, 'blackbox-auth-check', preflightCode, ...codexArgs);
    plan.dockerArgs.splice(index, 0,
      '--mount', `type=bind,src=${home},dst=${savedRoot}`,
      '--env', `CODEX_SQLITE_HOME=${savedRoot}`,
      '--interactive', '--tty', '--env', `TERM=${process.env.TERM || 'xterm-256color'}`);
    for (let attempt = 0; attempt < 2; attempt++) {
      const child = spawnProcess('docker', [...plan.dockerArgs], { stdio: 'inherit' });
      receipt.exit = await new Promise((resolve, reject) => {
        child.once('error', reject);
        child.once('exit', (code, signal) => resolve({ code, signal }));
      });
      // Retry a credential visibility failure only before the CLI starts.
      if (receipt.exit.code !== 78) break;
    }
    await saveReplacedMetadata(home, authHome);
    if (receipt.exit.code === 78) receipt.startupFailure = 'auth_mount';
    if (receipt.exit.code === 79) receipt.startupFailure = 'account_route';
    receipt.state = receipt.exit.code === 0 ? 'completed' : 'failed';
    return { state: receipt.state, exit: receipt.exit, receiptPath };
  } catch (error) {
    receipt.state = 'failed';
    receipt.error = error.message;
    throw error;
  } finally {
    try {
      await removeTemporaryHome(authHome, projectionRoot);
    } finally {
      await writeFile(receiptPath, JSON.stringify(receipt, null, 2), { mode: 0o600 });
    }
  }
}
