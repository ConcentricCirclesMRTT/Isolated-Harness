import test from 'node:test';
import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { buildImage, resolveCodexVersion } from '../src/images.mjs';

test('resolves latest before building and rejects invalid registry responses', async () => {
  let requests = 0;
  const fetchMetadata = async () => { requests++; return { ok: true, json: async () => ({ version: '0.165.0' }) }; };
  assert.equal(await resolveCodexVersion('latest', { fetchMetadata }), '0.165.0');
  assert.equal(await resolveCodexVersion('0.155.0', { fetchMetadata }), '0.155.0');
  assert.equal(requests, 1);
  await assert.rejects(resolveCodexVersion('latest', { fetchMetadata: async () => ({ ok: true, json: async () => ({ version: 'latest' }) }) }), { code: 'CODEX_VERSION_INVALID' });
  await assert.rejects(resolveCodexVersion('--invalid'), { code: 'CODEX_VERSION_INVALID' });
});

test('base-image readiness requires ps as well as a working Codex executable', async () => {
  let missingPs = true;
  const spawnProcess = (_command, args) => {
    const child = new EventEmitter(); child.stdout = new EventEmitter(); child.stderr = new EventEmitter();
    process.nextTick(() => {
      let code = 0;
      if (args.includes('--version')) child.stdout.emit('data', 'codex-cli 0.166.0');
      if (args.includes('--entrypoint') && args.includes('ps') && missingPs) { child.stderr.emit('data', 'ps is missing'); code = 1; }
      if (args[0] === 'image') child.stdout.emit('data', JSON.stringify({ Id: 'sha256:fixture', Os: 'linux', Architecture: 'arm64', Config: { Labels: {} } }));
      child.emit('close', code);
    });
    return child;
  };
  const options = { version: '0.166.0', spawnProcess, resolveProxy: async () => ({ environment: {} }) };
  await assert.rejects(buildImage(options), /ps is missing/);
  missingPs = false;
  assert.equal((await buildImage(options)).codexVersion, '0.166.0');
});
