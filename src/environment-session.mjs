import { cp, lstat, mkdir, mkdtemp, readFile, readdir, readlink, rename, rm, stat, writeFile } from 'node:fs/promises';
import { createReadStream, constants } from 'node:fs';
import { createHash, randomUUID } from 'node:crypto';
import { join, relative } from 'node:path';
import { defaultStateRoot } from './run.mjs';
import { resolveEnvironment } from './environments.mjs';
import { environmentRuntime, publishEnvironment, verifyImportedEnvironment } from './environment-manager.mjs';
import { dockerOutput } from './images.mjs';
import { lockEnvironment } from './environment-lock.mjs';
import { RunnerValidationError } from './errors.mjs';

const ignored = new Set(['__pycache__', '.cache', 'cache', '.links', 'runtime.json', '.environment-ready']);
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
  const key = createHash('sha256').update(environment.runtimeImageId ?? environment.imageId ?? environment.image).digest('hex');
  const directory = join(stateRoot, 'environment-seeds');
  const destination = join(directory, key);
  await mkdir(directory, { recursive: true, mode: 0o700 });
  const existing = await stat(join(destination, '.environment-ready')).catch(() => null);
  const hasPython = Boolean(environment.spec?.pip?.length);
  if (existing) {
    const metadata = await readFile(join(destination, '.environment-ready'), 'utf8').then(JSON.parse).catch(() => ({}));
    return { path: destination, layout: 'image', hasPython: metadata.hasPython ?? hasPython };
  }
  const staging = await mkdtemp(join(directory, '.seed-'));
  try {
    const output = await docker(['run', '--rm', '--read-only', '--network', 'none', '--cap-drop=ALL', '--security-opt=no-new-privileges',
      `--user=${process.getuid?.() ?? 1000}:${process.getgid?.() ?? 1000}`, '--entrypoint', 'sh',
      '--mount', `type=bind,src=${staging},dst=/out`, environment.image, '-c',
      'set -eu; mkdir -p /out/venv /out/browsers; if [ -d /opt/isolated-harness/python ]; then cp -a /opt/isolated-harness/python/. /out/venv/; fi; if [ -d /opt/ms-playwright ]; then cp -a /opt/ms-playwright/. /out/browsers/; fi; ln -s venv /out/python; if [ -x /out/venv/bin/python ]; then printf true; else printf false; fi']);
    const seededPython = output.trim() === 'true';
    await writeFile(join(staging, '.environment-ready'), JSON.stringify({ hasPython: seededPython }));
    try { await rename(staging, destination); }
    catch (error) { if (!['EEXIST', 'ENOTEMPTY'].includes(error.code)) throw error; await rm(staging, { recursive: true, force: true }); }
    return { path: destination, layout: 'image', hasPython: seededPython };
  } catch (error) { await rm(staging, { recursive: true, force: true }); throw error; }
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
  if (access === 'writable') {
    release = await lockEnvironment(selected.name, { stateRoot });
    try { selected = await resolveEnvironment(selected.name, { stateRoot }); access = environmentMode(selected, mode); }
    catch (error) { await release(); throw error; }
    if (access === 'readonly') { await release(); release = null; }
  }
  if (access === 'readonly') {
    const runtime = await environmentRuntime(selected, { stateRoot });
    return { environment: selected, mode: access, runtime, mounts: await environmentSessionMounts(runtime, false), direct: Boolean(runtime),
      async finish() { return { saved: false, revision: selected.revision ?? 1 }; }, async close() {} };
  }
  let destination;
  try {
    const base = await environmentRuntime(selected, { stateRoot }) ?? await imageSeed(selected, { stateRoot, docker });
    const dataRoot = join(stateRoot, 'environment-data', selected.name);
    await mkdir(dataRoot, { recursive: true, mode: 0o700 });
    destination = await mkdtemp(join(dataRoot, 'session-'));
    await cp(base.path, destination, { recursive: true, dereference: false, verbatimSymlinks: true, preserveTimestamps: true, mode: constants.COPYFILE_FICLONE });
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
      environment: selected, mode: access, runtime, mounts, direct: true,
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
          await publishEnvironment(manifest, stateRoot);
          return context.result = { saved: true, revision: manifest.revision };
        } catch (error) {
          throw new RunnerValidationError('ENVIRONMENT_SAVE_FAILED', `Environment changes could not be verified/saved; the previous revision is still selected. Changes remain at ${destination}. ${error.message}`);
        } finally { await release(); }
      },
      async close() { if (!finished) await context.finish({ save: false }); },
    };
    return context;
  } catch (error) {
    if (destination) await rm(destination, { recursive: true, force: true });
    await release();
    throw error;
  }
}
