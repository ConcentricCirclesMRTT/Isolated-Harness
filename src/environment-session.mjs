import { lstat, mkdir, mkdtemp, readFile, readdir, readlink, rename, rm, stat, symlink, writeFile } from 'node:fs/promises';
import { createReadStream } from 'node:fs';
import { createHash, randomUUID } from 'node:crypto';
import { join, relative } from 'node:path';
import { defaultStateRoot } from './run.mjs';
import { resolveEnvironment } from './environments.mjs';
import { environmentRuntime, publishEnvironment, verifyImportedEnvironment } from './environment-manager.mjs';
import { dockerOutput } from './images.mjs';
import { lockEnvironment } from './environment-lock.mjs';
import { RunnerValidationError } from './errors.mjs';
import { automaticallyCollectStorage, cloneEnvironmentTree, createStoragePin, environmentSeedKey, environmentSnapshot,
  touchEnvironmentSeed, withStorageLock, workMarker } from './environment-storage.mjs';

const ignored = new Set(['__pycache__', '.cache', 'cache', '.links', 'runtime.json', '.environment-ready', workMarker]);
export function environmentMode(environment, override) {
  const mode = override ?? environment.mode ?? 'writable';
  if (!['writable', 'readonly'].includes(mode)) throw new RunnerValidationError('ENVIRONMENT_MODE_INVALID', 'Environment mode must be writable or readonly.');
  return mode;
}
export async function environmentFingerprint(path) {
  const hash = createHash('sha256');
  async function visit(directory, prefix = '') {
    for (const entry of (await readdir(directory, { withFileTypes: true })).sort((a, b) => a.name.localeCompare(b.name))) {
      if (['__pycache__', '.cache', '.links'].includes(entry.name) || (!prefix && ignored.has(entry.name)) || entry.name.endsWith('.pyc')) continue;
      const file = join(directory, entry.name), name = prefix + '/' + entry.name;
      if (entry.isSymbolicLink()) hash.update('link\0' + name + '\0' + await readlink(file) + '\0');
      else if (entry.isDirectory()) { hash.update('dir\0' + name + '\0'); await visit(file, name); }
      else if (entry.isFile()) {
        const info = await stat(file);
        hash.update('file\0' + name + '\0' + (info.mode & 0o777) + '\0' + info.size + '\0');
        for await (const chunk of createReadStream(file)) hash.update(chunk);
      }
    }
  }
  await visit(path);
  return hash.digest('hex');
}

async function imageSeed(environment, { stateRoot, docker }) {
  const key = environmentSeedKey(environment);
  const directory = join(stateRoot, 'environment-seeds');
  const destination = join(directory, key);
  await mkdir(directory, { recursive: true, mode: 0o700 });
  const existing = await stat(join(destination, '.environment-ready')).catch(() => null);
  const hasPython = Boolean(environment.spec?.pip?.length);
  if (existing) {
    const metadata = await readFile(join(destination, '.environment-ready'), 'utf8').then(JSON.parse).catch(() => ({}));
    await touchEnvironmentSeed(destination);
    return { path: destination, layout: 'image', hasPython: metadata.hasPython ?? hasPython };
  }
  const staging = await mkdtemp(join(directory, '.seed-'));
  const container = 'isolated-harness-seed-' + randomUUID();
  try {
    // Probe as the session user, then copy from the stopped container through
    // Docker. Image files can be root-only (e.g. Playwright's *.deps files).
    // Unlike cp inside that container, docker cp can read those files and,
    // without --archive, gives the local copies to the calling host user.
    const output = await docker(['run', '--name', container, '--read-only', '--network', 'none', '--cap-drop=ALL', '--security-opt=no-new-privileges',
      `--user=${process.getuid?.() ?? 1000}:${process.getgid?.() ?? 1000}`, '--entrypoint', 'sh',
      environment.image, '-c',
      'set -eu; if [ -d /opt/isolated-harness/python ]; then echo venv; fi; if [ -d /opt/ms-playwright ]; then echo browsers; fi; if [ -x /opt/isolated-harness/python/bin/python ]; then echo python; fi']);
    const entries = new Set(output.trim().split(/\s+/));
    for (const [entry, source] of [['venv', '/opt/isolated-harness/python'], ['browsers', '/opt/ms-playwright']]) {
      const path = join(staging, entry);
      await mkdir(path, { mode: 0o700 });
      if (entries.has(entry)) await docker(['cp', `${container}:${source}/.`, path]);
    }
    await symlink('venv', join(staging, 'python'));
    const seededPython = entries.has('python');
    await writeFile(join(staging, '.environment-ready'), JSON.stringify({ hasPython: seededPython }));
    try { await rename(staging, destination); }
    catch (error) { if (!['EEXIST', 'ENOTEMPTY'].includes(error.code)) throw error; await rm(staging, { recursive: true, force: true }); }
    await touchEnvironmentSeed(destination);
    return { path: destination, layout: 'image', hasPython: seededPython };
  } catch (error) { await rm(staging, { recursive: true, force: true }); throw error; }
  finally { await docker(['rm', '--force', container]).catch(() => {}); }
}

/** Mutable tool directories only; never a host home, project, or Docker socket.
 * Image virtualenvs retain their original prefix for existing console scripts. */
export async function environmentSessionMounts(runtime, writable) {
  if (!runtime) return [];
  if (runtime.layout === 'image') {
    for (const entry of ['venv', 'browsers']) if (!(await lstat(join(runtime.path, entry))).isDirectory()) throw new RunnerValidationError('ENVIRONMENT_DATA_INVALID', 'Environment tool directories must be real managed directories.');
  }
  const suffix = writable ? '' : ',readonly';
  const args = ['--mount', `type=bind,src=${runtime.path},dst=/workspace/runtime${suffix}`,
    '--env', 'ISOLATED_HARNESS_ENVIRONMENT_DIRECT=1',
    '--env', `ISOLATED_HARNESS_ENVIRONMENT_MODE=${writable ? 'writable' : 'readonly'}`,
    '--env', 'PLAYWRIGHT_BROWSERS_PATH=/workspace/runtime/browsers'];
  if (runtime.layout === 'image') args.push('--mount', `type=bind,src=${join(runtime.path, 'venv')},dst=/opt/isolated-harness/python${suffix}`,
    '--mount', `type=bind,src=${join(runtime.path, 'browsers')},dst=/opt/ms-playwright${suffix}`);
  return args;
}

export async function prepareEnvironmentSession(environment, { mode, stateRoot = defaultStateRoot(), docker = dockerOutput, verify = verifyImportedEnvironment } = {}) {
  let selected = environment;
  let access = environmentMode(selected, mode);
  let release;
  if (access === 'writable') release = await lockEnvironment(selected.name, { stateRoot });
  let destination, usage;
  try {
    await withStorageLock(async () => {
      selected = await resolveEnvironment(selected.name, { stateRoot });
      if (release) access = environmentMode(selected, mode);
      usage = await createStoragePin({ environment: environmentSnapshot(selected), mode: access,
        seedKey: selected.runtime ? null : environmentSeedKey(selected) }, { stateRoot, lockHeld: true });
    }, { stateRoot });
    if (access === 'readonly') {
      if (release) { await release(); release = null; }
      const runtime = await environmentRuntime(selected, { stateRoot });
      let finished = false;
      const finish = async () => {
        if (!finished) {
          finished = true; await usage.close();
          await automaticallyCollectStorage({ stateRoot, docker });
        }
        return { saved: false, revision: selected.revision ?? 1 };
      };
      return { environment: selected, mode: access, runtime, mounts: await environmentSessionMounts(runtime, false), direct: Boolean(runtime),
        finish, close: finish };
    }
    const base = await environmentRuntime(selected, { stateRoot }) ?? await imageSeed(selected, { stateRoot, docker });
    const dataRoot = join(stateRoot, 'environment-data', selected.name);
    await mkdir(dataRoot, { recursive: true, mode: 0o700 });
    destination = await mkdtemp(join(dataRoot, 'session-'));
    await usage.update({ paths: [destination] });
    const copyMode = await cloneEnvironmentTree(base.path, destination);
    await writeFile(join(destination, workMarker), JSON.stringify({ state: 'working', pid: process.pid, updatedAt: Date.now() }));
    const before = await environmentFingerprint(destination);
    const runtime = { ...base, name: selected.name, path: destination, digest: before,
      entries: (await readdir(destination)).filter(name => !ignored.has(name)) };
    const mounts = await environmentSessionMounts(runtime, true);
    const cache = join(stateRoot, 'environment-download-cache', selected.platform?.replace('/', '-') ?? 'local');
    await mkdir(cache, { recursive: true, mode: 0o700 });
    mounts.push('--mount', `type=bind,src=${cache},dst=/run/environment-cache`,
      '--env', 'PIP_CACHE_DIR=/run/environment-cache/pip', '--env', 'npm_config_cache=/run/environment-cache/npm');
    let finished = false;
    const context = {
      environment: selected, mode: access, runtime, mounts, direct: true, copyMode,
      async finish({ save = true } = {}) {
        if (finished) return context.result;
        finished = true;
        try {
          const after = save ? await environmentFingerprint(destination) : before;
          if (!save || before === after) {
            await rm(destination, { recursive: true, force: true });
            return context.result = { saved: false, revision: selected.revision ?? 1 };
          }
          const manifest = { ...selected, mode: selected.mode ?? 'writable', revision: (selected.revision ?? 1) + 1,
            runtime: { name: selected.name, dataPath: relative(stateRoot, destination), digest: after,
              entries: (await readdir(destination)).filter(name => !ignored.has(name)),
              layout: runtime.layout, hasPython: runtime.hasPython !== false },
            baseSpec: selected.baseSpec ?? selected.spec, digest: after, status: 'ready', builtAt: new Date().toISOString() };
          const proof = await verify(manifest, { stateRoot });
          manifest.inventory = proof; manifest.verifiedAt = proof.verifiedAt;
          manifest.runtime.hasPython = Boolean(proof.python);
          // Preserve existing recipe constraints for retained packages and
          // include new dependencies in future explicit environment updates.
          const old = new Map((selected.spec.pip ?? []).map(p => [p.split('==')[0].toLowerCase().replaceAll('_', '-'), p]));
          manifest.spec = { ...selected.spec, pip: (proof.packages ?? []).filter(p => !['pip', 'setuptools', 'wheel'].includes(p.name.toLowerCase()))
            .map(p => old.get(p.name.toLowerCase().replaceAll('_', '-')) ?? p.name) };
          await writeFile(join(destination, workMarker), JSON.stringify({ state: 'saved', updatedAt: Date.now() }));
          await publishEnvironment(manifest, stateRoot);
          return context.result = { saved: true, revision: manifest.revision };
        } catch (error) {
          await writeFile(join(destination, workMarker), JSON.stringify({ state: 'failed', updatedAt: Date.now() })).catch(() => {});
          throw new RunnerValidationError('ENVIRONMENT_SAVE_FAILED', `Environment changes could not be verified/saved; the previous revision is still selected. Changes remain at ${destination}. ${error.message}`);
        } finally {
          await usage.close(); await release();
          await automaticallyCollectStorage({ stateRoot, docker });
        }
      },
      async close() { if (!finished) await context.finish({ save: false }); },
    };
    return context;
  } catch (error) {
    if (destination) await rm(destination, { recursive: true, force: true });
    if (usage) await usage.close();
    if (release) await release();
    throw error;
  }
}
