import { cp, lstat, mkdir, readFile, readdir, realpath, rename, rm, stat, statfs, utimes, writeFile } from 'node:fs/promises';
import { constants } from 'node:fs';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { createHash, randomUUID } from 'node:crypto';
import { join, resolve, sep } from 'node:path';
import { lockEnvironment } from './environment-lock.mjs';
import { dockerOutput } from './images.mjs';
import { defaultStateRoot } from './run.mjs';

const exec = promisify(execFile);
const GiB = 1024 ** 3;
export const storagePolicy = Object.freeze({ revisions: 2, seedBytes: 4 * GiB, downloadBytes: GiB, buildBytes: 4 * GiB, recoveryDays: 7 });
export const workMarker = '.environment-work.json';
const readJson = async path => JSON.parse(await readFile(path, 'utf8'));
const entries = async path => readdir(path, { withFileTypes: true }).catch(error => { if (error.code === 'ENOENT') return []; throw error; });
const inside = (root, path) => path === root || path.startsWith(root + sep);
const alive = pid => {
  if (!Number.isInteger(pid) || pid <= 0) return false;
  try { process.kill(pid, 0); return true; } catch (error) { return error.code !== 'ESRCH'; }
};
export const environmentSeedKey = environment => createHash('sha256')
  .update(environment.runtimeImageId ?? environment.imageId ?? environment.image).digest('hex');
export const storageOwnerLabel = 'io.isolated-harness.storage-owner';
export const storageOwner = async stateRoot => createHash('sha256').update(await realpath(stateRoot)).digest('hex');
export function environmentSnapshot(environment) {
  const { previous: _previous, ...snapshot } = environment;
  return snapshot;
}

export async function writeEnvironmentManifest(manifest, { stateRoot = defaultStateRoot() } = {}) {
  return withStorageLock(async () => {
    const directory = join(stateRoot, 'environments'), path = join(directory, manifest.name + '.json');
    await mkdir(directory, { recursive: true, mode: 0o700 });
    const before = await readJson(path).catch(error => { if (error.code === 'ENOENT') return null; throw error; });
    if (before) {
      const changed = before.image !== manifest.image || before.runtime?.dataPath !== manifest.runtime?.dataPath || before.digest !== manifest.digest;
      manifest.previous = changed ? environmentSnapshot(before) : before.previous;
    }
    const staging = path + '.' + randomUUID() + '.tmp';
    await writeFile(staging, JSON.stringify(manifest, null, 2) + '\n', { mode: 0o600, flag: 'wx' });
    await rename(staging, path);
    return manifest;
  }, { stateRoot });
}

// A short global gate makes session pins, publication and pruning atomic with
// respect to each other. Builds and interactive sessions do not hold this gate.
export async function withStorageLock(action, { stateRoot = defaultStateRoot(), waitMs = 60_000 } = {}) {
  const deadline = Date.now() + waitMs;
  let release;
  while (!release) {
    try { release = await lockEnvironment('storage', { stateRoot: join(stateRoot, 'storage-coordination') }); }
    catch (error) {
      if (error.code !== 'ENVIRONMENT_BUSY' || Date.now() >= deadline) throw error;
      await new Promise(resolve => setTimeout(resolve, 25));
    }
  }
  try { return await action(); } finally { await release(); }
}

export async function createStoragePin(record, { stateRoot = defaultStateRoot(), lockHeld = false } = {}) {
  const create = async () => {
    const directory = join(stateRoot, 'storage-usage');
    await mkdir(directory, { recursive: true, mode: 0o700 });
    const path = join(directory, randomUUID() + '.json');
    let current = { ...record, pid: process.pid, createdAt: Date.now() };
    await writeFile(path, JSON.stringify(current), { mode: 0o600, flag: 'wx' });
    return {
      async update(patch) {
        await withStorageLock(async () => {
          current = { ...current, ...patch };
          const temporary = path + '.tmp';
          await writeFile(temporary, JSON.stringify(current), { mode: 0o600 });
          await rename(temporary, path);
        }, { stateRoot });
      },
      async close() { await withStorageLock(() => rm(path, { force: true }), { stateRoot }); },
    };
  };
  return lockHeld ? create() : withStorageLock(create, { stateRoot });
}

/** Preserve literal symlinks and use the platform's native CoW implementation.
 * Node/libuv on macOS can reject FICLONE even when APFS supports clonefile. */
export async function cloneEnvironmentTree(source, destination, { platform = process.platform } = {}) {
  await mkdir(destination, { recursive: true, mode: 0o700 });
  if (platform === 'darwin') {
    await exec('/bin/cp', ['-cRpP', source + '/.', destination]);
    return 'macos-clone';
  }
  const options = { recursive: true, dereference: false, verbatimSymlinks: true, preserveTimestamps: true };
  try {
    await cp(source, destination, { ...options, mode: constants.COPYFILE_FICLONE_FORCE });
    return 'reflink';
  } catch (error) {
    if (!['ENOSYS', 'ENOTSUP', 'EOPNOTSUPP', 'EXDEV', 'EINVAL'].includes(error.code)) throw error;
    await rm(destination, { recursive: true, force: true });
    await cp(source, destination, options);
    return 'copy';
  }
}

async function safeDirectory(root, path) {
  const info = await lstat(path).catch(error => { if (error.code === 'ENOENT') return null; throw error; });
  return info?.isDirectory() && !info.isSymbolicLink() && inside(root, await realpath(path));
}
async function treeBytes(path) {
  const info = await lstat(path);
  if (info.isSymbolicLink()) return 0;
  if (!info.isDirectory()) return info.size;
  let bytes = 0;
  for (const entry of await entries(path)) bytes += await treeBytes(join(path, entry.name));
  return bytes;
}
async function cacheFiles(path) {
  const files = [];
  for (const entry of await entries(path)) {
    const child = join(path, entry.name);
    if (entry.isDirectory()) files.push(...await cacheFiles(child));
    else if (entry.isFile()) {
      const info = await stat(child);
      files.push({ path: child, bytes: info.size, usedAt: info.mtimeMs });
    }
  }
  return files;
}

function buildCacheRecords(output) {
  const records = [];
  for (const block of output.split(/\n\s*\n/)) {
    const field = name => block.match(new RegExp('^' + name + ':\\s*(.+)$', 'm'))?.[1]?.trim();
    const id = field('ID'), description = field('Description') ?? '';
    const size = field('Size')?.match(/^([\d.]+)\s*([kMGT]?B)$/);
    if (!id || !/^[a-z0-9]+$/.test(id) || !size) continue;
    const bytes = Number(size[1]) * ({ B: 1, kB: 1000, MB: 1000 ** 2, GB: 1000 ** 3, TB: 1000 ** 4 }[size[2]]);
    const used = field('Last used')?.match(/(\d+)\s+(second|minute|hour|day|week|month|year)s?\s+ago/);
    const age = used ? Number(used[1]) * ({ second: 1, minute: 60, hour: 3600, day: 86400, week: 604800, month: 2592000, year: 31536000 }[used[2]]) : 0;
    records.push({ id, bytes, age, reclaimable: field('Reclaimable') === 'true',
      owned: description.includes('isolated-harness'), shared: field('Shared') === 'true' });
  }
  return records;
}

/** Scoped inventory and pruning. Never invokes Docker system/builder prune or
 * follows host symlinks outside the runner's managed directories. */
export async function collectEnvironmentStorage({ stateRoot = defaultStateRoot(), dryRun = false,
  docker = dockerOutput, images = true, legacyImages = false, policy = storagePolicy, now = Date.now() } = {}) {
  policy = { ...storagePolicy, ...policy };
  // Published seeds are immutable. Pre-size them before taking the pin/publication
  // lock, and reuse a measurement only for the same directory incarnation.
  await mkdir(stateRoot, { recursive: true, mode: 0o700 });
  const root = await realpath(stateRoot);
  const seedRoot = join(root, 'environment-seeds');
  const measurements = new Map();
  if (await safeDirectory(root, seedRoot)) for (const entry of await entries(seedRoot)) {
    if (!entry.isDirectory() || !/^[a-f0-9]{64}$/.test(entry.name)) continue;
    const path = join(seedRoot, entry.name);
    try {
      const info = await lstat(path);
      if (info.isDirectory()) measurements.set(path, { info, bytes: await treeBytes(path) });
    } catch (error) {
      if (error.code !== 'ENOENT') throw error;
    }
  }
  const availableBytes = async () => {
    const fs = await statfs(root).catch(() => null);
    return fs ? fs.bavail * fs.bsize : null;
  };
  return withStorageLock(async () => {
    const freeBefore = dryRun ? null : await availableBytes();
    const report = { dryRun, policy, removed: [], images: [], logicalBytes: 0, deferred: [], warnings: [] };
    const protectedPaths = new Set(), protectedImages = new Set(), manifests = [], pins = [], busyNames = new Set();
    const protectPath = path => {
      if (!path) return;
      protectedPaths.add(resolve(root, path));
      // Docker Desktop commonly canonicalizes /var to /private/var.
      if (resolve(path).startsWith(resolve(stateRoot) + sep)) protectedPaths.add(resolve(root, resolve(path).slice(resolve(stateRoot).length + 1)));
    };
    const protectEnvironment = environment => {
      if (!environment) return;
      if (environment.runtime?.dataPath) protectPath(environment.runtime.dataPath);
      for (const key of ['image', 'imageId', 'runtimeImage', 'runtimeImageId', 'baseImageId']) if (environment[key]) protectedImages.add(environment[key]);
      if (environment.spec?.baseImage) protectedImages.add(environment.spec.baseImage);
    };
    for (const file of await entries(join(root, 'environments'))) {
      if (!file.isFile() || !file.name.endsWith('.json')) continue;
      const environment = await readJson(join(root, 'environments', file.name));
      manifests.push(environment); protectEnvironment(environment); protectEnvironment(environment.previous);
    }
    for (const file of await entries(join(root, 'environment-locks'))) {
      if (!file.isFile() || !file.name.endsWith('.lock')) continue;
      const owner = await readJson(join(root, 'environment-locks', file.name)).catch(() => null);
      // A newly created lock may not have its owner written yet.
      if (!owner || alive(owner.pid)) busyNames.add(file.name.slice(0, -5));
    }
    for (const file of await entries(join(root, 'storage-usage'))) {
      if (!file.isFile() || !file.name.endsWith('.json')) continue;
      const path = join(root, 'storage-usage', file.name), pin = await readJson(path);
      if (alive(pin.pid)) {
        pins.push(pin); protectEnvironment(pin.environment);
        for (const image of pin.images ?? []) protectedImages.add(image);
        for (const path of pin.paths ?? []) protectPath(path);
        if (pin.seedKey) protectPath(join(root, 'environment-seeds', pin.seedKey));
      } else if (!dryRun) await rm(path, { force: true });
    }
    let containersKnown = false;
    try {
      const ids = (await docker(['ps', '--all', '--quiet'])).trim().split(/\s+/).filter(Boolean);
      const containers = ids.length ? JSON.parse(await docker(['container', 'inspect', ...ids])) : [];
      if (!Array.isArray(containers)) throw new Error('Invalid Docker container inventory.');
      containersKnown = true;
      for (const container of containers) {
        if (container.Image) protectedImages.add(container.Image);
        if (container.Config?.Image) protectedImages.add(container.Config.Image);
        for (const mount of container.Mounts ?? []) if (mount.Type === 'bind') protectPath(mount.Source);
      }
    } catch (error) { report.warnings.push('Docker inventory unavailable; data/release/image pruning deferred: ' + error.message); }
    const inUse = path => [...protectedPaths].some(protectedPath => inside(path, protectedPath) || inside(protectedPath, path));
    const remove = async (path, kind, bytes) => {
      if (!inside(root, await realpath(path))) throw new Error('Refusing to prune a path outside managed storage.');
      report.removed.push({ path, kind, bytes }); report.logicalBytes += bytes;
      if (!dryRun) await rm(path, { recursive: true, force: true });
    };
    const dataRoot = join(root, 'environment-data');
    if (containersKnown && await safeDirectory(root, dataRoot)) for (const directory of await entries(dataRoot)) {
      if (!directory.isDirectory() || busyNames.has(directory.name)) continue;
      const environmentRoot = join(dataRoot, directory.name);
      const candidates = [];
      for (const entry of await entries(environmentRoot)) {
        if (!entry.isDirectory()) continue;
        const path = join(environmentRoot, entry.name);
        if (entry.name === 'runtimes') {
          for (const artifact of await entries(path)) if (artifact.isDirectory()) candidates.push(join(path, artifact.name));
        } else candidates.push(path);
      }
      for (const path of candidates) {
        if (inUse(path) || !await safeDirectory(root, path)) continue;
        const work = await readJson(join(path, workMarker)).catch(() => null);
        if (work && ((work.state === 'working' && alive(work.pid)) ||
          (['working', 'failed'].includes(work.state) && now - work.updatedAt < policy.recoveryDays * 86400_000))) {
          report.deferred.push({ path, reason: 'recovery' }); continue;
        }
        await remove(path, 'revision', await treeBytes(path));
      }
    }
    const seeds = [];
    if (await safeDirectory(root, seedRoot)) for (const entry of await entries(seedRoot)) {
      if (!entry.isDirectory()) continue;
      const path = join(seedRoot, entry.name), info = await stat(path);
      if (!await safeDirectory(root, path)) continue;
      // An interrupted export has no ready marker. Leave fresh/active work.
      if (entry.name.startsWith('.seed-') && (busyNames.size || now - info.mtimeMs < 86400_000)) continue;
      const measured = measurements.get(path);
      const sameDirectory = measured && measured.info.dev === info.dev && measured.info.ino === info.ino && measured.info.ctimeMs === info.ctimeMs;
      seeds.push({ path, bytes: sameDirectory ? measured.bytes : await treeBytes(path), usedAt: info.mtimeMs });
    }
    let seedBytes = seeds.reduce((sum, seed) => sum + seed.bytes, 0);
    for (const seed of seeds.sort((a, b) => a.usedAt - b.usedAt)) {
      if (seedBytes <= policy.seedBytes) break;
      if (!containersKnown || inUse(seed.path) || busyNames.size) continue;
      await remove(seed.path, 'seed', seed.bytes); seedBytes -= seed.bytes;
    }
    let programBusy = false;
    const programRoot = join(root, 'harness-programs');
    if (await safeDirectory(root, programRoot)) for (const harness of await entries(programRoot)) {
      if (!harness.isDirectory()) continue;
      for (const platform of await entries(join(programRoot, harness.name))) {
        if (!platform.isDirectory()) continue;
        const path = join(programRoot, harness.name, platform.name);
        const lock = await lstat(join(path, '.update-lock')).catch(() => null);
        const owner = lock ? await readJson(join(path, '.update-lock/owner.json')).catch(() => null) : null;
        if (lock && (alive(owner?.pid) || (!owner && now - lock.mtimeMs < 60_000))) { programBusy = true; continue; }
        if (!containersKnown) continue;
        const current = await readJson(join(path, 'current.json')).catch(() => null);
        const active = pins.filter(pin => pin.program?.id === harness.name);
        if (active.some(pin => !pin.program.root)) { programBusy = true; continue; }
        // Pre-pin launchers mount the whole program root. Retain it until
        // those sessions close; new launchers pin their initial release.
        if (inUse(path) && !active.length) continue;
        const releases = [];
        for (const release of await entries(join(path, 'releases'))) if (release.isDirectory()) {
          const releasePath = join(path, 'releases', release.name);
          const metadata = await readJson(join(releasePath, 'release.json')).catch(() => null);
          if (!metadata) continue;
          releases.push({ path: releasePath, release: release.name, usedAt: Date.parse(metadata.installedAt) || (await stat(releasePath)).mtimeMs });
        }
        releases.sort((a, b) => b.usedAt - a.usedAt);
        const keep = new Set([current?.release, current?.previousRelease, ...active.map(pin => pin.program.release)]);
        if (!current?.previousRelease) for (const release of releases.filter(r => r.release !== current?.release).slice(0, policy.revisions - 1)) keep.add(release.release);
        const openedAt = active.length ? Math.min(...active.map(pin => pin.createdAt)) : Infinity;
        for (const release of releases) if (!keep.has(release.release) && release.usedAt < openedAt) {
          await remove(release.path, 'harness-release', await treeBytes(release.path));
        }
      }
    }
    const downloads = [];
    for (const name of ['environment-download-cache', 'harness-download-cache']) {
      const path = join(root, name);
      if (await safeDirectory(root, path)) downloads.push(...await cacheFiles(path));
    }
    let downloadBytes = downloads.reduce((sum, file) => sum + file.bytes, 0);
    const downloadsBusy = busyNames.size || programBusy || pins.some(pin => pin.mode === 'writable' || (pin.program && !pin.program.root)) ||
      ['environment-download-cache', 'harness-download-cache'].some(name => inUse(join(root, name)));
    if (containersKnown && !downloadsBusy) for (const file of downloads.sort((a, b) => a.usedAt - b.usedAt)) {
      if (downloadBytes <= policy.downloadBytes) break;
      await remove(file.path, 'download', file.bytes); downloadBytes -= file.bytes;
    }
    report.cacheBytes = { seeds: seedBytes, downloads: downloadBytes };
    if (seedBytes > policy.seedBytes || downloadBytes > policy.downloadBytes) report.deferred.push({ reason: 'cache in use; cap will be enforced after sessions/installers close' });
    if (images && containersKnown && (busyNames.size || programBusy)) report.deferred.push({ reason: 'image/build cleanup deferred while writers or installers are active' });
    if (images && containersKnown && !busyNames.size && !programBusy) {
      const inventory = (await docker(['image', 'ls', '--no-trunc', '--format', '{{json .}}'])).trim().split('\n').filter(Boolean).map(JSON.parse);
      const owned = inventory.filter(image => typeof image.Repository === 'string' &&
        (image.Repository.startsWith('isolated-harness-env-') || ['isolated-harness-runtime', 'isolated-harness-runtime-source', 'isolated-harness-runtime-build', 'isolated-harness-base'].includes(image.Repository)));
      const ids = [...new Set(owned.map(image => image.ID))];
      const details = ids.length ? JSON.parse(await docker(['image', 'inspect', ...ids])) : [];
      if (!Array.isArray(details)) throw new Error('Invalid Docker image inventory.');
      const owners = new Map(details.map(image => [image.Id, image.Config?.Labels?.[storageOwnerLabel]]));
      const owner = await storageOwner(root);
      const ledgerPath = join(root, 'storage-legacy-images.json');
      const legacy = await readJson(ledgerPath).catch(error => { if (error.code === 'ENOENT') return {}; throw error; });
      const recordedLegacy = { ...legacy };
      // Keep one fallback final image for old registrations without history.
      for (const environment of manifests.filter(environment => !environment.previous)) {
        const older = inventory.find(image => image.Repository === 'isolated-harness-env-' + environment.name && !protectedImages.has(image.ID) &&
          !protectedImages.has(image.Repository + ':' + image.Tag));
        if (older) protectedImages.add(older.ID);
      }
      for (const image of owned) {
        const tag = image.Repository + ':' + image.Tag;
        const imageOwner = owners.get(image.ID);
        if (imageOwner && imageOwner !== owner) continue;
        if (!imageOwner && legacy[tag] !== image.ID) {
          if (!legacyImages) continue;
          if (image.Repository.startsWith('isolated-harness-env-') &&
            !manifests.some(environment => image.Repository === 'isolated-harness-env-' + environment.name)) continue;
        }
        if (!imageOwner) recordedLegacy[tag] = image.ID;
        if (protectedImages.has(tag) || protectedImages.has(image.ID)) continue;
        if (!dryRun) {
          try { await docker(['image', 'rm', tag]); }
          catch (error) { report.warnings.push('Retained image ' + tag + ': ' + error.message); continue; }
        }
        report.images.push(tag);
      }
      if (!dryRun && legacyImages) {
        const staging = ledgerPath + '.tmp';
        await writeFile(staging, JSON.stringify(recordedLegacy, null, 2) + '\n', { mode: 0o600 });
        await rename(staging, ledgerPath);
      }
      try {
        const args = ['buildx', 'du', '--verbose'];
        const all = buildCacheRecords(await docker(args));
        const cache = all.filter(record => record.owned && !record.shared);
        let bytes = cache.reduce((sum, record) => sum + record.bytes, 0);
        report.buildCache = { bytes, removed: [] };
        if (bytes > policy.buildBytes) {
          if (dryRun) {
            for (const record of cache.sort((a, b) => b.age - a.age)) {
              if (bytes <= policy.buildBytes) break;
              if (!record.reclaimable) continue;
              report.buildCache.removed.push(record.id); bytes -= record.bytes;
            }
          } else {
            // The threshold is ours; BuildKit's byte target would count other
            // projects too. On overflow, clear only reclaimable records in our
            // namespace. No --all: shared image layers remain protected.
            // Displayed immutable IDs cannot always prune mutable partners.
            await docker(['buildx', 'prune', '--filter', 'description~=isolated-harness', '--force']);
            const remaining = buildCacheRecords(await docker(args));
            const ids = new Set(remaining.map(record => record.id));
            report.buildCache.removed = cache.filter(record => !ids.has(record.id)).map(record => record.id);
            bytes = remaining.filter(record => record.owned && !record.shared).reduce((sum, record) => sum + record.bytes, 0);
          }
        }
        report.buildCache.bytes = bytes;
        if (bytes > policy.buildBytes) {
          report.buildCache.retainedBytes = bytes;
          report.deferred.push({ reason: 'Docker retained build-cache records after scoped cleanup; retry after image/container references change' });
        }
      } catch (error) { report.warnings.push('Scoped BuildKit cache cleanup unavailable: ' + error.message); }
    }
    if (freeBefore !== null) {
      const freeAfter = await availableBytes();
      if (freeAfter !== null) report.filesystemAvailableBytesDelta = freeAfter - freeBefore;
    }
    return report;
  }, { stateRoot });
}

export async function automaticallyCollectStorage(options) {
  try { return await collectEnvironmentStorage({ images: false, ...options }); }
  catch (error) { return { warnings: [error.message] }; }
}

export async function touchEnvironmentSeed(path) {
  const now = new Date();
  await utimes(path, now, now);
}
