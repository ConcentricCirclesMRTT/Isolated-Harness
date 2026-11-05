import test from 'node:test';
import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { copyFile, mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { tmpdir } from 'node:os';

const exec = promisify(execFile);

async function fixture({ ps = false, supportsNoDaemon = true, id = 'codex-cli' } = {}) {
  const root = await mkdtemp(join(tmpdir(), 'isolated-harness-client-'));
  const bin = join(root, 'releases', 'fixture', 'bin');
  const path = join(root, 'path');
  await mkdir(bin, { recursive: true });
  await mkdir(path);
  await copyFile(new URL('../src/harness-client.mjs', import.meta.url), join(root, 'client.mjs'));
  await writeFile(join(root, 'current.json'), JSON.stringify({ release: 'fixture' }));
  await writeFile(join(root, 'session.json'), JSON.stringify({ id, command: 'codex', programRoot: root }));
  const help = `Commands:\n  exec        Run non-interactively\n  resume      Resume a session\n  fork        Fork a session\n  app-server  Run app server\nOptions:\n${supportsNoDaemon ? '      --no-daemon  Disable background server\n' : ''}`;
  await writeFile(join(bin, 'codex'), `#!${process.execPath}\nconst args = process.argv.slice(2);\nconsole.log(args.includes('--help') ? ${JSON.stringify(help)} : JSON.stringify(args));\n`, { mode: 0o755 });
  if (ps) await writeFile(join(path, 'ps'), `#!${process.execPath}\nconsole.log(process.pid);\n`, { mode: 0o755 });
  return {
    run: (...args) => exec(process.execPath, [join(root, 'client.mjs'), 'codex', ...args], { env: { ...process.env, PATH: path }, timeout: 10000 }),
    close: () => rm(root, { recursive: true, force: true }),
  };
}

test('old images without ps use no-daemon for Codex TUI, resume and fork', async () => {
  const f = await fixture();
  try {
    for (const args of [[], ['draw a plan'], ['--cd', '/workspace', 'resume', '--last'], ['--model', 'fixture', 'fork', 'thread-id']]) {
      const result = await f.run(...args);
      assert.deepEqual(JSON.parse(result.stdout), ['--no-daemon', ...args]);
      assert.match(result.stderr, /ps is unavailable/);
    }
  } finally { await f.close(); }
});

test('compatibility leaves other Codex commands, explicit flags, and remote connections unchanged', async () => {
  const f = await fixture();
  try {
    for (const args of [['exec', 'task'], ['app-server', '--stdio'], ['--no-daemon', 'resume', '--last'], ['--remote', 'ws://localhost:5000'], ['--version']]) {
      const result = await f.run(...args);
      assert.deepEqual(JSON.parse(result.stdout), args);
      assert.equal(result.stderr, '');
    }
  } finally { await f.close(); }
});

test('images with ps, older Codex versions, and other harnesses receive their original arguments', async () => {
  for (const options of [{ ps: true }, { supportsNoDaemon: false }, { id: 'other-harness' }]) {
    const f = await fixture(options);
    try {
      const result = await f.run('resume', '--last');
      assert.deepEqual(JSON.parse(result.stdout), ['resume', '--last']);
      assert.equal(result.stderr, '');
    } finally { await f.close(); }
  }
});
