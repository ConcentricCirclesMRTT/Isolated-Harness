import test from 'node:test';
import assert from 'node:assert/strict';
import { lstat, mkdir, mkdtemp, readFile, readlink, rm, symlink, utimes, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { cloneEnvironmentTree, collectEnvironmentStorage, createStoragePin, storageOwner,
  storageOwnerLabel, storagePolicy, workMarker, writeEnvironmentManifest } from '../src/environment-storage.mjs';
import { lockEnvironment } from '../src/environment-lock.mjs';

const noContainers = async args => args[0] === 'ps' ? '' : args[0] === 'image' && args[1] === 'ls' ? '' : '[]';
const json = path => readFile(path, 'utf8').then(JSON.parse);
const exists = path => lstat(path).then(() => true, error => { if (error.code === 'ENOENT') return false; throw error; });
async function fixture() {
  const root = await mkdtemp(join(tmpdir(), 'environment-storage-test-'));
  const options = { stateRoot: root, docker: noContainers };
  async function revision(number) {
    const dataPath = 'environment-data/tools/revision-' + number, path = join(root, dataPath);
    await mkdir(path, { recursive: true }); await writeFile(join(path, 'tool.txt'), 'revision ' + number);
    return { version: 'v1', name: 'tools', revision: number, digest: String(number), image: 'fixture:' + number, runtime: { dataPath } };
  }
  return { root, options, revision, close: () => rm(root, { recursive: true, force: true }) };
}

test('retains current, previous and active-reader revisions, then reclaims the closed reader revision', async () => {
  const f = await fixture(); let reader;
  try {
    const one = await f.revision(1); await writeEnvironmentManifest(one, f.options);
    reader = await createStoragePin({ environment: one, mode: 'readonly' }, f.options);
    await writeEnvironmentManifest(await f.revision(2), f.options);
    await writeEnvironmentManifest(await f.revision(3), f.options);
    const current = await json(join(f.root, 'environments/tools.json'));
    assert.equal(current.previous.revision, 2); assert.equal(current.previous.previous, undefined);
    assert.equal((await collectEnvironmentStorage(f.options)).removed.length, 0);
    await reader.close();
    const plan = await collectEnvironmentStorage({ ...f.options, dryRun: true });
    assert.equal(plan.removed.length, 1); assert.equal(plan.removed[0].kind, 'revision');
    assert.equal(await exists(join(f.root, one.runtime.dataPath)), true);
    await collectEnvironmentStorage(f.options);
    assert.equal(await exists(join(f.root, one.runtime.dataPath)), false);
    assert.equal(await exists(join(f.root, current.previous.runtime.dataPath)), true);
    assert.equal(await exists(join(f.root, current.runtime.dataPath)), true);
  } finally { await reader?.close(); await f.close(); }
});

test('Docker bind mounts protect revisions even without a live launcher pin', async () => {
  const f = await fixture();
  try {
    const one = await f.revision(1);
    await writeEnvironmentManifest(await f.revision(2), f.options);
    let mounted = true;
    const docker = async args => args[0] === 'ps' ? mounted ? 'container-id' : '' :
      args[0] === 'container' ? JSON.stringify([{ Image: 'sha256:old', Mounts: [{ Type: 'bind', Source: join(f.root, one.runtime.dataPath) }] }]) : '[]';
    await collectEnvironmentStorage({ ...f.options, docker, images: false });
    assert.equal(await exists(join(f.root, one.runtime.dataPath)), true);
    mounted = false;
    await collectEnvironmentStorage({ ...f.options, docker, images: false });
    assert.equal(await exists(join(f.root, one.runtime.dataPath)), false);
  } finally { await f.close(); }
});

test('maintenance leases and recovery retention protect unfinished work without retaining it forever', async () => {
  const f = await fixture(); let release;
  try {
    const one = await f.revision(1), two = await f.revision(2), three = await f.revision(3);
    await writeFile(join(f.root, one.runtime.dataPath, workMarker), JSON.stringify({ state: 'failed', updatedAt: Date.now() }));
    await writeFile(join(f.root, two.runtime.dataPath, workMarker), JSON.stringify({ state: 'failed', updatedAt: Date.now() - 8 * 86400_000 }));
    release = await lockEnvironment('tools', f.options);
    await collectEnvironmentStorage(f.options);
    assert.equal(await exists(join(f.root, two.runtime.dataPath)), true);
    await release();
    const report = await collectEnvironmentStorage(f.options);
    assert.equal(await exists(join(f.root, one.runtime.dataPath)), true);
    assert.equal(await exists(join(f.root, two.runtime.dataPath)), false);
    assert.equal(await exists(join(f.root, three.runtime.dataPath)), false);
    assert.ok(report.deferred.some(entry => entry.reason === 'recovery'));
  } finally { await release?.(); await f.close(); }
});

test('enforces seed/download limits by age, honors pins and never follows an external symlink', async () => {
  const f = await fixture(); let usage;
  const outside = await mkdtemp(join(tmpdir(), 'unmanaged-cache-test-'));
  try {
    const seedOne = join(f.root, 'environment-seeds/old'), seedTwo = join(f.root, 'environment-seeds/new');
    await mkdir(seedOne, { recursive: true }); await mkdir(seedTwo);
    await writeFile(join(seedOne, 'browser'), Buffer.alloc(64)); await writeFile(join(seedTwo, 'browser'), Buffer.alloc(64));
    await utimes(seedOne, 1, 1); await utimes(seedTwo, 2, 2);
    const cache = join(f.root, 'environment-download-cache'); await mkdir(cache);
    await writeFile(join(cache, 'old'), Buffer.alloc(64)); await writeFile(join(cache, 'new'), Buffer.alloc(64));
    await utimes(join(cache, 'old'), 1, 1); await utimes(join(cache, 'new'), 2, 2);
    await writeFile(join(outside, 'keep'), Buffer.alloc(128)); await symlink(outside, join(cache, 'external'));
    usage = await createStoragePin({ paths: [seedOne] }, f.options);
    const policy = { ...storagePolicy, seedBytes: 64, downloadBytes: 64 };
    const report = await collectEnvironmentStorage({ ...f.options, policy });
    assert.equal(await exists(seedOne), true); assert.equal(await exists(seedTwo), false);
    assert.equal(await exists(join(cache, 'old')), false); assert.equal(await exists(join(cache, 'new')), true);
    assert.equal(await exists(join(outside, 'keep')), true);
    assert.deepEqual(report.cacheBytes, { seeds: 64, downloads: 64 });
    await writeFile(join(cache, 'another'), Buffer.alloc(64));
    await usage.update({ mode: 'writable' });
    const active = await collectEnvironmentStorage({ ...f.options, policy });
    assert.equal(active.cacheBytes.downloads, 128);
    assert.ok(active.deferred.length);
  } finally { await usage?.close(); await f.close(); await rm(outside, { recursive: true, force: true }); }
});

test('defers destructive cleanup when Docker cannot establish which files are mounted', async () => {
  const f = await fixture();
  try {
    const one = await f.revision(1);
    const report = await collectEnvironmentStorage({ ...f.options, docker: async () => { throw new Error('Docker unavailable'); } });
    assert.equal(await exists(join(f.root, one.runtime.dataPath)), true);
    assert.equal(report.removed.length, 0); assert.match(report.warnings[0], /Docker inventory unavailable/);
  } finally { await f.close(); }
});

test('image pruning honors storage ownership, environment revisions, containers and other repositories', async () => {
  const f = await fixture();
  try {
    const owner = await storageOwner(f.root), commands = [];
    const rows = [
      ['isolated-harness-env-tools', 'current', 'current', owner],
      ['isolated-harness-env-tools', 'previous', 'previous', owner],
      ['isolated-harness-env-tools', 'obsolete', 'obsolete', owner],
      ['isolated-harness-env-tools', 'foreign', 'foreign', 'another-state-root'],
      ['isolated-harness-env-tools', 'legacy', 'legacy', null],
      ['isolated-harness-env-tools', 'running', 'running', owner],
      ['other-project', 'latest', 'other', null],
    ].map(([Repository, Tag, id, label]) => ({ Repository, Tag, ID: 'sha256:' + id, label }));
    await writeEnvironmentManifest({ version: 'v1', name: 'tools', digest: '1', image: 'isolated-harness-env-tools:previous', imageId: 'sha256:previous' }, f.options);
    await writeEnvironmentManifest({ version: 'v1', name: 'tools', digest: '2', image: 'isolated-harness-env-tools:current', imageId: 'sha256:current' }, f.options);
    const docker = async args => {
      commands.push(args);
      if (args[0] === 'ps') return 'container';
      if (args[0] === 'container') return JSON.stringify([{ Image: 'sha256:running', Mounts: [] }]);
      if (args[1] === 'ls') return rows.map(row => JSON.stringify(row)).join('\n');
      if (args[1] === 'inspect') return JSON.stringify(rows.map(row => ({ Id: row.ID, Config: { Labels: row.label ? { [storageOwnerLabel]: row.label } : {} } })));
      assert.equal(args[1], 'rm'); return '';
    };
    const report = await collectEnvironmentStorage({ ...f.options, docker });
    assert.deepEqual(report.images, ['isolated-harness-env-tools:obsolete']);
    assert.deepEqual(commands.filter(args => args[1] === 'rm'), [['image', 'rm', 'isolated-harness-env-tools:obsolete']]);
  } finally { await f.close(); }
});

test('program cleanup keeps current/previous releases and releases pinned by a session', async () => {
  const f = await fixture(); let usage;
  try {
    const root = join(f.root, 'harness-programs/codex-cli/linux-arm64');
    for (let i = 1; i <= 3; i++) {
      const path = join(root, 'releases', String(i)); await mkdir(path, { recursive: true });
      await writeFile(join(path, 'release.json'), JSON.stringify({ installedAt: new Date(i * 1000).toISOString() }));
    }
    await writeFile(join(root, 'current.json'), JSON.stringify({ release: '3', previousRelease: '2' }));
    usage = await createStoragePin({ program: { id: 'codex-cli', root, release: '1' } }, f.options);
    await collectEnvironmentStorage(f.options);
    assert.equal(await exists(join(root, 'releases/1')), true);
    await usage.close(); await collectEnvironmentStorage(f.options);
    assert.equal(await exists(join(root, 'releases/1')), false);
    assert.equal(await exists(join(root, 'releases/2')), true);
    assert.equal(await exists(join(root, 'releases/3')), true);
  } finally { await usage?.close(); await f.close(); }
});

test('platform cloning preserves symlinks, private file modes and independent writes', async () => {
  const f = await fixture();
  try {
    const source = join(f.root, 'source'), destination = join(f.root, 'destination');
    await mkdir(source); await writeFile(join(source, 'private'), 'original', { mode: 0o600 });
    await symlink('private', join(source, 'link'));
    const mode = await cloneEnvironmentTree(source, destination);
    if (process.platform === 'darwin') assert.equal(mode, 'macos-clone');
    assert.equal(await readlink(join(destination, 'link')), 'private');
    assert.equal((await lstat(join(destination, 'private'))).mode & 0o777, 0o600);
    await writeFile(join(destination, 'private'), 'changed');
    assert.equal(await readFile(join(source, 'private'), 'utf8'), 'original');
  } finally { await f.close(); }
});

test('build cache cleanup scopes deletions to Harness and excludes unrelated caches from its budget', async () => {
  const f = await fixture();
  try {
    const commands = [], remaining = new Set(['oldcache', 'newcache']);
    const docker = async args => {
      commands.push(args);
      if (args[0] === 'ps' || args[0] === 'image') return '';
      if (args[1] === 'du') return [...remaining].map(id =>
        `ID:\t${id}\nReclaimable:\ttrue\nSize:\t64B\nDescription:\tcached mount /var/cache/isolated-harness-pip\nLast used:\t${id === 'oldcache' ? 5 : 1} days ago\n`).join('\n') +
        '\nID:\tunrelated\nReclaimable:\ttrue\nSize:\t1GB\nDescription:\tother project cache\nLast used:\t10 days ago\n';
      assert.deepEqual(args, ['buildx', 'prune', '--filter', 'description~=isolated-harness', '--force']);
      remaining.clear(); return '';
    };
    const report = await collectEnvironmentStorage({ ...f.options, docker, policy: { ...storagePolicy, buildBytes: 64 } });
    assert.deepEqual(report.buildCache, { bytes: 0, removed: ['oldcache', 'newcache'] });
    assert.equal(commands.some(args => args[1] === 'prune' && !args.includes('description~=isolated-harness')), false);
  } finally { await f.close(); }
});

test('explicit legacy image adoption allows later automatic retention without accepting a retargeted tag', async () => {
  const f = await fixture();
  try {
    const owner = await storageOwner(f.root);
    let rows = [
      { Repository: 'isolated-harness-env-tools', Tag: 'current', ID: 'sha256:current' },
      { Repository: 'isolated-harness-env-tools', Tag: 'older', ID: 'sha256:older' },
    ];
    const docker = async args => {
      if (args[0] === 'ps') return '';
      if (args[0] === 'buildx') return '';
      if (args[1] === 'ls') return rows.map(row => JSON.stringify(row)).join('\n');
      if (args[1] === 'inspect') return JSON.stringify(rows.map(row => ({ Id: row.ID, Config: { Labels: row.owner ? { [storageOwnerLabel]: row.owner } : {} } })));
      assert.equal(args[1], 'rm'); return '';
    };
    await writeEnvironmentManifest({ version: 'v1', name: 'tools', digest: 'one', image: 'isolated-harness-env-tools:current', imageId: 'sha256:current' }, f.options);
    await collectEnvironmentStorage({ ...f.options, docker, legacyImages: true });
    assert.equal((await json(join(f.root, 'storage-legacy-images.json')))['isolated-harness-env-tools:older'], 'sha256:older');
    rows.unshift({ Repository: 'isolated-harness-env-tools', Tag: 'new', ID: 'sha256:new', owner });
    await writeEnvironmentManifest({ version: 'v1', name: 'tools', digest: 'two', image: 'isolated-harness-env-tools:new', imageId: 'sha256:new' }, f.options);
    assert.deepEqual((await collectEnvironmentStorage({ ...f.options, docker })).images, ['isolated-harness-env-tools:older']);
    rows = rows.map(row => row.Tag === 'older' ? { ...row, ID: 'sha256:retargeted' } : row);
    assert.deepEqual((await collectEnvironmentStorage({ ...f.options, docker })).images, []);
  } finally { await f.close(); }
});

test('reports Docker-retained cache records instead of claiming the cache cap was enforced', async () => {
  const f = await fixture();
  try {
    const docker = async args => {
      if (args[0] === 'ps' || args[0] === 'image') return '';
      if (args[1] === 'du') return 'ID:\tretained\nReclaimable:\ttrue\nSize:\t128B\nDescription:\tisolated-harness dependency\nLast used:\t2 days ago\n';
      assert.deepEqual(args, ['buildx', 'prune', '--filter', 'description~=isolated-harness', '--force']); return '';
    };
    const report = await collectEnvironmentStorage({ ...f.options, docker, policy: { ...storagePolicy, buildBytes: 64 } });
    assert.equal(report.buildCache.bytes, 128); assert.equal(report.buildCache.retainedBytes, 128);
    assert.deepEqual(report.buildCache.removed, []);
    assert.ok(report.deferred.some(entry => entry.reason.includes('Docker retained')));
  } finally { await f.close(); }
});
