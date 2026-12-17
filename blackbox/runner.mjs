import { readFile, writeFile } from 'node:fs/promises';
import { writeFileSync, readdirSync, rmSync, mkdirSync, mkdtempSync, statSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { spawn, execFileSync } from 'node:child_process';
import { dirname, join } from 'node:path';
import { randomUUID } from 'node:crypto';
import { isIP } from 'node:net';
import { startCodexRun } from '../src/run.mjs';
import { interactiveRun } from './interactive-run.mjs';
import { PROFILE, renderConfig, validateSnapshots } from './capable-policy.mjs';

const specPath = process.argv[2];
const spec = JSON.parse(await readFile(specPath, 'utf8'));
await validateSnapshots(specPath, spec);
const interactive = process.argv.includes('--interactive');
const probe = process.argv.includes('--probe');
if (interactive && probe) throw new Error('Probe cannot be interactive');
const probeCode = probe ? await readFile(new URL('./isolation_probe.py', import.meta.url), 'utf8') : null;
if (spec.chat || spec.network || spec.workingDirectory !== '/output' || spec.isolation?.profile !== 'offline' ||
    Object.values(spec.capabilities?.inherit ?? {}).some(Boolean) ||
    spec.capabilities?.mcps?.length || spec.capabilities?.plugins?.length ||
    spec.mounts?.length !== 2 || spec.mounts[0].containerPath !== '/input' || spec.mounts[0].mode !== 'ro' ||
    spec.mounts[1].containerPath !== '/output' || spec.mounts[1].mode !== 'rw') {
  throw new Error('Invalid blind-test isolation policy');
}
const name = `blackbox-${randomUUID()}`;
const gateway = `${name}-gateway`;
const volume = `${name}-socket`;
const builtinVolume = `${name}-builtins`;
const capable = spec.harness.runtimeProfile === PROFILE;
const agent = `${name}-agent`;
const addresses = JSON.parse(process.env.BLACKBOX_MODEL_ADDRESSES || '{}');
const docHosts = JSON.parse(await readFile(new URL('./runtime/public-doc-hosts.json', import.meta.url), 'utf8'));
const dnsArgs = [];
for (const [host, ips] of Object.entries(addresses)) {
  if (![...docHosts, 'api.openai.com', 'chatgpt.com'].includes(host) || !Array.isArray(ips) || !ips.length || ips.some(ip => !isIP(ip))) {
    throw new Error('Invalid model DNS mapping');
  }
  for (const ip of ips) dnsArgs.push('--add-host', `${host}:${ip}`);
}
const docker = args => execFileSync('docker', args, { encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'], timeout: 30000 });
let interactiveOwner;
if (interactive) {
  // A Terminal can disappear while its container still owns SQLite handles.
  // The run directory's filesystem identity survives renaming; copies are distinct.
  const runDirectory = statSync(dirname(specPath), { bigint: true });
  interactiveOwner = `mrtt.blackbox.interactive-run=${runDirectory.dev}.${runDirectory.ino}`;
  const owner = docker(['ps', '--filter', `label=${interactiveOwner}`, '--format', '{{.Names}}']).trim();
  if (owner) throw new Error(`原对话的容器仍在占用这轮文件（${owner}）。请在原窗口输入 /exit，再打开这轮对话。`);
}
if (spec.harness.imageDigest) {
  const digest = docker(['image', 'inspect', spec.harness.image, '--format', '{{.Id}}']).trim();
  if (digest !== spec.harness.imageDigest) throw new Error('Image changed since this test was prepared');
}
let stopping = false;
let credentialProjectionRoot;
function cleanup() {
  for (const container of [agent, gateway]) {
    try { docker(['rm', '--force', container]); } catch {}
  }
  try { docker(['volume', 'rm', volume]); } catch {}
  if (capable) try { docker(['volume', 'rm', builtinVolume]); } catch {}
}
function cleanupSessionHomes() {
  if (credentialProjectionRoot) {
    try { rmSync(join(credentialProjectionRoot, 'codex-home', 'auth.json'), { force: true }); } catch {}
    try { rmSync(credentialProjectionRoot, { recursive: true, force: true }); } catch {}
  }
  const state = join(dirname(specPath), 'state');
  try {
    for (const item of readdirSync(join(state, 'runs'), { withFileTypes: true })) {
      if (!item.isDirectory()) continue;
      const home = join(state, 'runs', item.name, 'codex-home');
      if (interactive && item.name === 'interactive') {
        rmSync(join(home, 'auth.json'), { force: true });
        writeFileSync(join(home, 'auth.json'), '', { mode: 0o600, flag: 'wx' });
      } else {
        rmSync(home, { recursive: true, force: true });
      }
    }
  } catch {}
  try { rmSync(join(state, 'credential-projections'), { recursive: true, force: true }); } catch {}
}
for (const signal of ['SIGINT', 'SIGTERM', 'SIGHUP']) process.on(signal, () => {
  if (stopping) return;
  stopping = true;
  cleanup();
  cleanupSessionHomes();
  process.exit(130);
});
try {
  docker(['volume', 'create', volume]);
  if (capable) docker(['volume', 'create', builtinVolume]);
  docker(['run', '-d', '--rm', '--name', gateway, '--read-only', '--cap-drop=ALL',
    '--security-opt=no-new-privileges', '--pids-limit=128', '--memory=1g',
    '--tmpfs', '/tmp:rw,nosuid,nodev,mode=1777,size=128m',
    '--mount', `type=volume,src=${volume},dst=/socket`,
    ...(capable && process.platform === 'darwin' && !process.env.DOCKER_HOST ? ['--env', 'BLACKBOX_DESKTOP_EGRESS=1'] : []),
    ...dnsArgs,
    process.env.BLACKBOX_GATEWAY_IMAGE ?? 'isolated-harness-blackbox:gateway-v1']);
  docker(['exec', gateway, 'python3', '-c',
    'import os,time\nfor _ in range(200):\n if os.path.exists("/socket/proxy.sock") and os.path.exists("/socket/ca.pem"): break\n time.sleep(.05)\nelse: raise SystemExit(1)']);
  await writeFile(join(dirname(specPath), 'network-policy.json'), JSON.stringify({
    agentNetwork: 'none', gatewayTransport: 'unix-socket',
    connectHosts: ['api.openai.com', 'chatgpt.com'], port: 443,
    rejectNonPublicAddresses: true, webSearch: 'disabled', publicDocs: 'allowlisted-readonly',
    apiPathFilter: true, accountHistoryApis: 'denied', trustCertificate: 'ephemeral-per-run',
    gatewayHasInputOrCredentials: false,
    publicModelAddresses: addresses,
  }, null, 2));
  const run = interactive ? interactiveRun : startCodexRun;
  // The private home is mounted as a directory. Only this run's state is
  // mounted alongside it, so external-drive file mounts cannot hide the login.
  if (interactive) credentialProjectionRoot = mkdtempSync(join(tmpdir(), 'blackbox-auth-'));
  const result = await run(spec, {
    stateRoot: join(dirname(specPath), 'state'),
    // Codex ships in the pinned agent image. Avoid installing another copy
    // under this run or adding an update channel to the offline container.
    async createProgramSession({ image, offline }) {
      if (!offline) throw new Error('Blackbox requires an offline agent');
      return {
        program: { version: spec.harness.cliVersion ?? null, release: image },
        command: ['codex'], dockerArgs: [], async close() {},
      };
    },
    async registerCapabilities({ skills, mcps, plugins }, { sessionCodexHome }) {
      if (mcps.length || plugins.length) throw new Error('Unexpected capabilities');
      const registered = [];
      for (const { id, digest, version } of skills) {
        mkdirSync(join(sessionCodexHome, 'skills', id), { recursive: true, mode: 0o700 });
        registered.push({ id, digest, version, source: 'session://skills/' + id });
      }
      return { skills: registered, mcps: [], plugins: [] };
    },
    credentialProjectionRoot,
    resume: process.argv.includes('--resume'),
    onEvent: event => process.stdout.write(`${JSON.stringify(event)}\n`),
    spawnProcess(command, args, options) {
      if (command !== 'docker' || args[args.indexOf('--network') + 1] !== 'none') throw new Error('Network policy violation');
      const stateDestination = interactive ? ',dst=/run/blackbox-state' : ',dst=/run/codex-home';
      const homeMount = args.find(arg => arg.startsWith('type=bind,src=') && arg.endsWith(stateDestination));
      const home = homeMount.slice('type=bind,src='.length, -stateDestination.length);
      // Docker otherwise creates this nested mount point as root on native macOS disks.
      if (capable && !interactive) mkdirSync(join(home, '.agents', 'skills'), { recursive: true, mode: 0o700 });
      writeFileSync(join(home, 'config.toml'), renderConfig(spec), { mode: 0o600 });
      for (let i = args.length - 2; i >= 0; i--) {
        if (args[i] === '--tmpfs' && args[i + 1].startsWith('/tmp:')) args.splice(i, 2);
      }
      const imageIndex = args.lastIndexOf(spec.harness.image);
      if (imageIndex < 0) throw new Error('Missing expected image');
      if (probe) args.splice(imageIndex + 1, Infinity, 'python3', '-c', probeCode);
      args.splice(imageIndex, 0, '--name', agent, '--pids-limit=512', '--memory=6g', '--cpus=4',
        ...(interactiveOwner ? ['--label', interactiveOwner] : []),
        '--tmpfs', '/tmp:rw,noexec,nosuid,nodev,mode=1777,size=1g',
        '--mount', `type=volume,src=${volume},dst=/gateway,readonly`,
        ...(capable ? ['--mount', `type=volume,src=${builtinVolume},dst=/run/codex-home/.agents/skills,readonly`] : []),
        ...spec.capabilities.skills.flatMap(skill => ['--mount', `type=bind,src=${skill.source},dst=/run/codex-home/skills/${skill.id},readonly`]),
        '--env', 'VISUAL=nano', '--env', 'EDITOR=nano',
        '--env', 'HTTPS_PROXY=http://127.0.0.1:18080', '--env', 'HTTP_PROXY=http://127.0.0.1:18080',
        '--env', 'https_proxy=http://127.0.0.1:18080', '--env', 'http_proxy=http://127.0.0.1:18080',
        '--env', 'SSL_CERT_FILE=/gateway/ca.pem', '--env', 'REQUESTS_CA_BUNDLE=/gateway/ca.pem',
        '--env', 'CODEX_CA_CERTIFICATE=/gateway/ca.pem',
        '--env', 'NODE_EXTRA_CA_CERTS=/gateway/ca.pem',
        '--entrypoint', '/usr/local/bin/blackbox-entrypoint');
      return spawn(command, args, options);
    },
  });
  process.stdout.write(`${JSON.stringify({ type: 'result', ...result })}\n`);
  try {
    const routes = docker(['exec', gateway, 'python3', '-c', 'from pathlib import Path; p=Path("/tmp/route-audit.jsonl"); print(p.read_text() if p.exists() else "",end="")']);
    if (routes) await writeFile(join(dirname(specPath), 'network-audit.jsonl'), routes, {mode: 0o600});
    const audit = docker(['exec', gateway, 'python3', '-c', 'from pathlib import Path; p=Path("/socket/rejections.jsonl"); print(p.read_text() if p.exists() else "",end="")']);
    if (audit) await writeFile(join(dirname(specPath), 'network-rejections.jsonl'), audit, {mode: 0o600});
  } catch {}
  process.exitCode = result.state === 'completed' ? 0 : 1;
} finally {
  cleanup();
  cleanupSessionHomes();
}
