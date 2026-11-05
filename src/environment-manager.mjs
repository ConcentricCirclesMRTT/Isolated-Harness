import { lstat, mkdir, mkdtemp, readFile, readdir, realpath, rm, stat, writeFile } from 'node:fs/promises';
import { randomUUID, createHash } from 'node:crypto';
import { join, relative, resolve, sep } from 'node:path';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';
import { defaultStateRoot } from './run.mjs';
import { buildEnvironment, environmentDirectory, environmentManifestPath, listEnvironmentRecords, loadEnvironmentSpec, parseEnvironmentSpec, resolveEnvironment, verifyEnvironment } from './environments.mjs';
import { importRuntime, listRuntimes } from './runtimes.mjs';
import { dockerOutput } from './images.mjs';
import { resolveHostProxy, readMacOsTrustBundle } from './network.mjs';
import { RunnerValidationError } from './errors.mjs';
import { lockEnvironment } from './environment-lock.mjs';
import { automaticallyCollectStorage, cloneEnvironmentTree, withStorageLock, writeEnvironmentManifest, workMarker } from './environment-storage.mjs';

const entrypoint = fileURLToPath(new URL('./runtime-entrypoint.sh', import.meta.url));
const requirement = /^[A-Za-z0-9][A-Za-z0-9._-]*(?:==[A-Za-z0-9.*+!._-]+)?$/;
const readJson = async path => JSON.parse(await readFile(path, 'utf8'));
const digest = value => createHash('sha256').update(JSON.stringify(value)).digest('hex');
export async function publishEnvironment(manifest, stateRoot) {
  environmentManifestPath(manifest.name, stateRoot);
  return writeEnvironmentManifest(manifest, { stateRoot });
}
function recipe(manifest) {
  const { source: _source, trustedCaFile: _ca, ...spec } = manifest.spec;
  if (manifest.trust === 'explicit-file') throw new RunnerValidationError('ENVIRONMENT_SPEC_REQUIRED', 'This environment uses a private CA file. Supply its original --spec file to update it.');
  return parseEnvironmentSpec(spec);
}

/** One-time, metadata-only adoption. Original artifacts and old command names
 * remain usable; migration markers prevent removed environments reappearing. */
export async function migrateLegacyEnvironments({ stateRoot = defaultStateRoot() } = {}) {
  const runtimes = await listRuntimes({ stateRoot });
  if (!runtimes.length) return;
  const records = await listEnvironmentRecords({ stateRoot });
  const markers = join(stateRoot, 'environment-migrations');
  await mkdir(markers, { recursive: true, mode: 0o700 });
  await mkdir(environmentDirectory(stateRoot), { recursive: true, mode: 0o700 });
  for (const runtime of runtimes) {
    const marker = join(markers, `${runtime.name}.json`);
    try { await stat(marker); continue; } catch (error) { if (error.code !== 'ENOENT') throw error; }
    const adopted = records.find(item => item.legacyRuntimeName === runtime.name);
    let name = adopted?.name ?? runtime.name;
    let suffix = 0;
    while (!adopted && records.some(item => item.name === name)) name = `${runtime.name.slice(0, 40)}-import-${runtime.digest.slice(0, 8)}-${++suffix}`;
    if (!adopted) {
      const base = records.find(item => item.name === 'drawing-review-v1' && !item.runtime)
        ?? records.find(item => item.spec?.workspaceRuntime && !item.runtime);
      const image = base?.image ?? 'codex-cli:local';
      const manifest = {
        version: 'v1', name, mode: 'writable', revision: 1, status: 'unverified', image,
        parentEnvironment: base?.name ?? null, legacyRuntimeName: runtime.name,
        platform: base?.platform ?? null,
        digest: digest({ image, runtime: runtime.digest }),
        runtime: { name, dataPath: relative(stateRoot, runtime.path), digest: runtime.digest, entries: runtime.entries },
        spec: parseEnvironmentSpec({ version: 'v1', name, baseImage: base?.spec?.baseImage ?? 'codex-cli:local', workspaceRuntime: true }),
        builtAt: runtime.importedAt,
      };
      // Never overwrite a previously selected environment during migration.
      try { await writeFile(environmentManifestPath(name, stateRoot), JSON.stringify(manifest, null, 2) + '\n', { mode: 0o600, flag: 'wx' }); records.push(manifest); }
      catch (error) {
        if (error.code !== 'EEXIST') throw error;
        if ((await readJson(environmentManifestPath(name, stateRoot))).legacyRuntimeName !== runtime.name) continue;
      }
    }
    await writeFile(marker, JSON.stringify({ environment: name }) + '\n', { mode: 0o600 });
  }
}

export async function environmentRuntime(environment, { stateRoot = defaultStateRoot() } = {}) {
  if (!environment.runtime) return null;
  const path = await realpath(resolve(stateRoot, environment.runtime.dataPath));
  const root = await realpath(stateRoot);
  if (!path.startsWith(root + sep)) throw new RunnerValidationError('ENVIRONMENT_DATA_INVALID', 'Environment data must be inside managed storage.');
  for (const entry of ['python', 'venv', 'browsers']) {
    if (!(await stat(join(path, entry))).isDirectory()) throw new RunnerValidationError('ENVIRONMENT_DATA_INVALID', `Environment is missing ${entry}/.`);
  }
  if (environment.runtime.layout === 'image') for (const entry of ['venv', 'browsers']) {
    if (!(await lstat(join(path, entry))).isDirectory()) throw new RunnerValidationError('ENVIRONMENT_DATA_INVALID', 'Environment tool mounts must be real managed directories.');
  }
  return { ...environment.runtime, path };
}

export function environmentRuntimeArgs(runtimePath, { writable = false, cachePath, trustPath, network = false, networkEnvironment = {}, layout } = {}) {
  const args = ['run', '--rm', '--read-only', '--cap-drop=ALL', '--security-opt=no-new-privileges',
    `--user=${process.getuid?.() ?? 1000}:${process.getgid?.() ?? 1000}`,
    '--network', network ? 'bridge' : 'none', '--entrypoint', 'sh',
    '--tmpfs', '/tmp:rw,nosuid,size=256m', '--tmpfs', '/workspace:rw,mode=1777,size=32m',
    '--env', 'HOME=/tmp', '--env', 'ISOLATED_HARNESS_MANAGED_RUNTIME=/run/managed-runtime',
    '--env', 'PLAYWRIGHT_BROWSERS_PATH=/workspace/runtime/browsers',
    '--mount', `type=bind,src=${runtimePath},dst=/run/managed-runtime${writable ? '' : ',readonly'}`,
    '--mount', `type=bind,src=${entrypoint},dst=/run/environment-entrypoint.sh,readonly`];
  if (layout === 'image') args.push('--mount', `type=bind,src=${join(runtimePath, 'venv')},dst=/opt/isolated-harness/python${writable ? '' : ',readonly'}`, '--mount', `type=bind,src=${join(runtimePath, 'browsers')},dst=/opt/ms-playwright${writable ? '' : ',readonly'}`);
  if (cachePath) args.push('--mount', `type=bind,src=${cachePath},dst=/run/environment-cache`, '--env', 'PIP_CACHE_DIR=/run/environment-cache/pip', '--env', 'npm_config_cache=/run/environment-cache/npm');
  if (trustPath) args.push('--mount', `type=bind,src=${trustPath},dst=/run/environment-trust.pem,readonly`,
    '--env', 'PIP_CERT=/run/environment-trust.pem', '--env', 'NODE_EXTRA_CA_CERTS=/run/environment-trust.pem');
  for (const [key, value] of Object.entries(networkEnvironment)) args.push('--env', `${key}=${value}`);
  return args;
}
const invoke = (args, image, command) => [...args, image, '-c', 'mkdir -p /workspace/runtime; exec sh /run/environment-entrypoint.sh "$@"', 'environment', ...command];
const inventoryScript = `import importlib.metadata as m, json, os, sys
packages = sorted([{"name": d.metadata["Name"], "version": d.version} for d in m.distributions() if d.metadata["Name"]], key=lambda p: p["name"].lower())
entries = os.listdir("/run/managed-runtime/browsers")
browsers = [name for name in ["chromium", "firefox", "webkit"] if any(e.startswith(name + "-") for e in entries)]
print(json.dumps({"packages": packages, "browsers": browsers, "python": sys.version.split()[0]}))`;
async function inventory(environment, options = {}) {
  const runtime = await environmentRuntime(environment, options);
  if (runtime.hasPython === false) {
    const available = await dockerOutput(invoke(environmentRuntimeArgs(runtime.path, { layout: runtime.layout }), environment.image,
      ['sh', '-c', 'if [ -x /workspace/runtime/venv/bin/python ]; then printf yes; else printf no; fi']), { spawnProcess: options.spawnProcess });
    if (available !== 'yes') return { packages: [], browsers: [], python: null };
  }
  return JSON.parse(await dockerOutput(invoke(environmentRuntimeArgs(runtime.path, { layout: runtime.layout }), environment.image,
    ['/workspace/runtime/venv/bin/python', '-c', inventoryScript]), { spawnProcess: options.spawnProcess }));
}
export async function verifyImportedEnvironment(environment, options = {}) {
  const runtime = await environmentRuntime(environment, options);
  const installed = await inventory(environment, options);
  const code = ['import json, ssl'];
  if (installed.browsers.length && installed.packages.some(p => p.name.toLowerCase() === 'playwright')) {
    code.push('from playwright.sync_api import sync_playwright', 'with sync_playwright() as p:');
    for (const browser of installed.browsers) code.push(`    browser = p.${browser}.launch(headless=True)`, '    browser.close()');
  }
  await dockerOutput(invoke(environmentRuntimeArgs(runtime.path, { layout: runtime.layout }), environment.image,
    installed.python ? ['/workspace/runtime/venv/bin/python', '-c', code.join('\n')] : ['/usr/local/bin/node', '--version']), { spawnProcess: options.spawnProcess });
  const npmScript = `const fs=require("node:fs"),path=require("node:path"); const root="/run/managed-runtime/npm/lib/node_modules"; const packages=[];
if(fs.existsSync(root)) for(const item of fs.readdirSync(root)) { if(item.startsWith("."))continue; const names=item.startsWith("@")?fs.readdirSync(path.join(root,item)).map(name=>item+"/"+name):[item]; for(const name of names) { try {const pkg=JSON.parse(fs.readFileSync(path.join(root,name,"package.json"),"utf8")); packages.push({name:pkg.name,version:pkg.version});} catch {} } }
console.log(JSON.stringify(packages));`;
  const npmOutput = await dockerOutput(invoke(environmentRuntimeArgs(runtime.path, { layout: runtime.layout }), environment.image,
    ['/usr/local/bin/node', '-e', npmScript]), { spawnProcess: options.spawnProcess });
  const npmPackages = npmOutput ? JSON.parse(npmOutput) : [];
  return { verified: true, name: environment.name, image: environment.image, network: 'none', ...installed, npmPackages, verifiedAt: new Date().toISOString() };
}

export async function importEnvironment(options = {}) {
  const stateRoot = options.stateRoot ?? defaultStateRoot();
  const release = await lockEnvironment(options.name, { stateRoot });
  let result;
  try { result = await importEnvironmentLocked({ ...options, stateRoot }); }
  finally { await release(); }
  await automaticallyCollectStorage({ stateRoot, docker: args => dockerOutput(args, { spawnProcess: options.spawnProcess }) });
  return result;
}

async function importEnvironmentLocked({ name, source, baseEnvironment, replace = false, includeCache = false, stateRoot = defaultStateRoot(), spawnProcess } = {}) {
  environmentManifestPath(name, stateRoot);
  await migrateLegacyEnvironments({ stateRoot });
  const records = await listEnvironmentRecords({ stateRoot });
  const previous = records.find(item => item.name === name);
  if (previous && !replace) throw new RunnerValidationError('ENVIRONMENT_EXISTS', 'That environment already exists. Use environment update to replace its revision.');
  const baseName = baseEnvironment ?? previous?.parentEnvironment;
  const base = baseName ? await resolveEnvironment(baseName, { stateRoot })
    : previous ? undefined : records.find(item => item.name === 'drawing-review-v1' && !item.runtime)
      ?? records.find(item => item.spec?.workspaceRuntime && !item.runtime);
  const dataRoot = join(stateRoot, 'environment-data', name);
  // The existing importer validates/copies executable entries and excludes
  // download caches. It is now an internal storage implementation.
  const artifact = await importRuntime({ name: randomUUID(), source, includeCache, stateRoot: dataRoot });
  const manifest = {
    version: 'v1', name, mode: previous?.mode ?? 'writable', revision: (previous?.revision ?? (previous ? 1 : 0)) + 1, image: base?.image ?? previous?.image ?? 'codex-cli:local',
    ...(previous?.legacyRuntimeName ? { legacyRuntimeName: previous.legacyRuntimeName } : {}),
    parentEnvironment: base?.name ?? null, platform: base?.platform ?? null,
    runtime: { name, dataPath: relative(stateRoot, artifact.path), digest: artifact.digest, entries: artifact.entries },
    spec: parseEnvironmentSpec({ version: 'v1', name, baseImage: base?.spec?.baseImage ?? previous?.spec?.baseImage ?? 'codex-cli:local', workspaceRuntime: true }),
    builtAt: new Date().toISOString(),
  };
  try {
    const proof = await verifyImportedEnvironment(manifest, { stateRoot, spawnProcess });
    manifest.status = 'ready'; manifest.inventory = proof;
    manifest.digest = digest({ image: manifest.image, runtime: artifact.digest });
    await publishEnvironment(manifest, stateRoot);
    return manifest;
  } catch (error) { await rm(artifact.path, { recursive: true, force: true }); throw error; }
}

export async function updateEnvironment(name, options = {}) {
  if (options.updates?.has(name)) return options.updates.get(name);
  const stateRoot = options.stateRoot ?? defaultStateRoot();
  const release = await lockEnvironment(name, { stateRoot });
  let result;
  try { result = await updateEnvironmentLocked(name, { ...options, stateRoot }); }
  finally { await release(); }
  await automaticallyCollectStorage({ stateRoot, images: true, docker: args => dockerOutput(args, { spawnProcess: options.spawnProcess }) });
  return result;
}

async function updateEnvironmentLocked(name, { specPath, source, stateRoot = defaultStateRoot(), spawnProcess, updates = new Map(), visiting = new Set(), ...buildOptions } = {}) {
  if (updates.has(name)) return updates.get(name);
  if (source) {
    if (specPath) throw new RunnerValidationError('ENVIRONMENT_UPDATE_INVALID', 'Choose either --source or --spec for an update.');
    await resolveEnvironment(name, { stateRoot });
    const imported = await importEnvironmentLocked({ name, source, replace: true, stateRoot, spawnProcess });
    updates.set(name, imported);
    return imported;
  }
  if (visiting.has(name)) throw new RunnerValidationError('ENVIRONMENT_CYCLE', 'Environment base references contain a cycle.');
  visiting.add(name);
  const previous = await resolveEnvironment(name, { stateRoot });
  const context = await mkdtemp(join(tmpdir(), 'isolated-harness-update-'));
  try {
    const spec = specPath ? await loadEnvironmentSpec(specPath) : recipe(previous);
    if (spec.name !== name) throw new RunnerValidationError('ENVIRONMENT_NAME_MISMATCH', 'The update specification must retain the environment name.');
    let manifest;
    if (!previous.runtime) {
      const path = join(context, 'environment.json');
      const { source: _source, ...raw } = spec;
      await writeFile(path, JSON.stringify(raw));
      manifest = await buildEnvironment(path, { stateRoot, spawnProcess, refresh: true, lockHeld: true, ...buildOptions });
    } else {
      let image = previous.image;
      let refreshedBase;
      let executionImage;
      if (previous.runtime.layout === 'image') {
        const baseSpec = specPath ? { ...spec } : { ...(previous.baseSpec ?? previous.spec) };
        delete baseSpec.source;
        if (!specPath) delete baseSpec.trustedCaFile;
        const basePath = join(context, 'base.json');
        await writeFile(basePath, JSON.stringify(baseSpec));
        refreshedBase = await buildEnvironment(basePath, { stateRoot, spawnProcess, refresh: true, register: false, lockHeld: true, ...buildOptions });
        executionImage = refreshedBase;
        image = refreshedBase.image;
      } else if (previous.parentEnvironment) {
        const base = await updateEnvironment(previous.parentEnvironment, { stateRoot, spawnProcess, updates, visiting, ...buildOptions });
        executionImage = base;
        image = base.image;
      }
      const runtime = await environmentRuntime(previous, { stateRoot });
      const installed = await inventory(previous, { stateRoot, spawnProcess });
      const constraints = new Map(spec.pip.map(p => [p.split('==')[0].toLowerCase().replaceAll('_', '-'), p]));
      const requested = specPath ? spec.pip : installed.packages.filter(p => !['pip', 'setuptools', 'wheel'].includes(p.name.toLowerCase()))
        .map(p => constraints.get(p.name.toLowerCase().replaceAll('_', '-')) ?? p.name);
      if (requested.some(item => !requirement.test(item))) throw new RunnerValidationError('ENVIRONMENT_PACKAGES_INVALID', 'Imported package names cannot be updated safely; provide an explicit --spec.');
      const destination = join(stateRoot, 'environment-data', name, randomUUID());
      await mkdir(destination, { recursive: true, mode: 0o700 });
      try {
        await cloneEnvironmentTree(runtime.path, destination);
        for (const entry of ['cache', '.cache', 'runtime.json', '.environment-ready', workMarker]) await rm(join(destination, entry), { recursive: true, force: true });
        const copied = await readdir(destination);
        const proxy = await (buildOptions.resolveProxy ?? resolveHostProxy)();
        const trust = await (buildOptions.readTrustBundle ?? readMacOsTrustBundle)();
        const trustPath = trust ? join(context, 'trust.pem') : undefined;
        if (trust) await writeFile(trustPath, trust, { mode: 0o600 });
        const cachePath = join(stateRoot, 'environment-download-cache', previous.platform?.replace('/', '-') ?? 'local');
        await mkdir(cachePath, { recursive: true, mode: 0o700 });
        const browsers = specPath ? spec.playwright : installed.packages.some(p => p.name.toLowerCase() === 'playwright') ? installed.browsers : [];
        const hasPython = previous.runtime.hasPython !== false;
        const script = [
          'set -eu',
          'target=/workspace/runtime/venv/bin/python',
          'pip_python=/opt/isolated-harness/python/bin/python',
          hasPython ? 'if [ ! -x "$pip_python" ]; then pip_python="$target"; "$target" -m ensurepip --upgrade; fi' : 'true',
          requested.length ? `"$pip_python" -m pip --python "$target" install --upgrade ${requested.map(p => "'" + p + "'").join(' ')}` : 'true',
          hasPython ? 'if [ -d /run/managed-runtime/pillow ]; then "$pip_python" -m pip --python "$target" install --upgrade --target /run/managed-runtime/pillow pillow; fi' : 'true',
          'if [ -d /run/managed-runtime/npm/lib/node_modules ]; then /usr/local/bin/npm update --global --prefix /run/managed-runtime/npm; fi',
          browsers.length ? `mkdir -p /run/environment-cache/browsers; cp -a /run/managed-runtime/browsers/. /run/environment-cache/browsers/; PLAYWRIGHT_SKIP_BROWSER_GC=1 PLAYWRIGHT_BROWSERS_PATH=/run/environment-cache/browsers "$target" -m playwright install ${browsers.join(' ')}; cp -a /run/environment-cache/browsers/. /run/managed-runtime/browsers/` : 'true',
        ].join('\n');
        await dockerOutput(invoke(environmentRuntimeArgs(destination, { writable: true, network: true, networkEnvironment: proxy.environment, cachePath, trustPath, layout: previous.runtime.layout }),
          image, ['sh', '-c', script]), { spawnProcess });
        manifest = { ...previous, image, spec, ...(executionImage ? { imageId: executionImage.imageId } : {}), revision: (previous.revision ?? 1) + 1,
          runtime: { ...previous.runtime, entries: copied, dataPath: relative(stateRoot, destination) }, builtAt: new Date().toISOString() };
        const proof = await verifyImportedEnvironment(manifest, { stateRoot, spawnProcess });
        manifest.inventory = proof; manifest.status = 'ready';
        if (refreshedBase) {
          manifest.baseSpec = refreshedBase.spec;
          for (const key of ['baseImageId', 'runtimeImage', 'runtimeImageId', 'runtimeDigest', 'dependencies', 'inputDigest', 'codexVersion', 'trust', 'trustDigest']) {
            manifest[key] = refreshedBase[key];
          }
        }
        manifest.digest = digest({ image, revision: manifest.revision, inventory: proof.packages });
        manifest.runtime.digest = manifest.digest;
        await publishEnvironment(manifest, stateRoot);
      } catch (error) { await rm(destination, { recursive: true, force: true }); throw error; }
    }
    updates.set(name, manifest);
    return manifest;
  } finally { visiting.delete(name); await rm(context, { recursive: true, force: true }); }
}

export async function removeEnvironment(name, options = {}) {
  const stateRoot = options.stateRoot ?? defaultStateRoot();
  const release = await lockEnvironment(name, { stateRoot });
  let result;
  try { result = await removeEnvironmentLocked(name, { ...options, stateRoot }); }
  finally { await release(); }
  const storage = await automaticallyCollectStorage({ stateRoot, images: true, docker: args => dockerOutput(args, { spawnProcess: options.spawnProcess }) });
  return { ...result, storage };
}

async function removeEnvironmentLocked(name, { stateRoot = defaultStateRoot(), spawnProcess } = {}) {
  const environment = await resolveEnvironment(name, { stateRoot });
  const records = await listEnvironmentRecords({ stateRoot });
  const dependents = records.filter(item => item.parentEnvironment === name);
  if (dependents.length) throw new RunnerValidationError('ENVIRONMENT_IN_USE', `This environment is the base of ${dependents.map(item => item.name).join(', ')}. Remove those registrations first.`);
  await withStorageLock(() => rm(environmentManifestPath(name, stateRoot)), { stateRoot });
  return { name, removed: true };
}

export async function verifyAndRecordEnvironment(name, options = {}) {
  const stateRoot = options.stateRoot ?? defaultStateRoot();
  const before = await resolveEnvironment(name, { stateRoot });
  const proof = await verifyEnvironment(name, options);
  let release;
  try { release = await lockEnvironment(name, { stateRoot }); }
  catch (error) { if (error.code === 'ENVIRONMENT_BUSY') return proof; throw error; }
  try {
    const current = await resolveEnvironment(name, { stateRoot });
    if (current.digest === before.digest) await publishEnvironment({ ...current, status: 'ready', verifiedAt: proof.verifiedAt,
      ...(proof.packages ? { inventory: proof } : {}) }, stateRoot);
  } finally { await release(); }
  return proof;
}

export async function setEnvironmentMode(name, mode, { stateRoot = defaultStateRoot() } = {}) {
  if (!['writable', 'readonly'].includes(mode)) throw new RunnerValidationError('ENVIRONMENT_MODE_INVALID', 'Environment mode must be writable or readonly.');
  const release = await lockEnvironment(name, { stateRoot });
  try {
    const environment = await resolveEnvironment(name, { stateRoot });
    const updated = { ...environment, mode };
    await publishEnvironment(updated, stateRoot);
    return updated;
  } finally { await release(); }
}
