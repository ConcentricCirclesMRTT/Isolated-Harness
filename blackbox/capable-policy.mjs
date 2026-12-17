import { readdir, lstat, readFile, realpath } from 'node:fs/promises';
import { join, dirname, resolve } from 'node:path';
import { createReadStream } from 'node:fs';
import { createHash } from 'node:crypto';

export const PROFILE = 'capable-history-isolated-v1';
export const BUILTINS = ['blackbox-runtime', 'pdf', 'documents', 'spreadsheets', 'presentations', 'skill-creator', 'review-agent'];

export function renderConfig(spec) {
  const capable = spec.harness.runtimeProfile === PROFILE;
  const model = spec.harness.model ?? 'gpt-6.1-sol';
  const effort = spec.harness.reasoningEffort ?? 'xhigh';
  if (!/^[A-Za-z0-9][A-Za-z0-9._-]{1,95}$/.test(model) || !['low', 'medium', 'high', 'xhigh', 'max', 'ultra'].includes(effort)) {
    throw new Error('Invalid model configuration');
  }
  const selectedSkills = spec.capabilities.skills.map(skill => `/run/codex-home/skills/${skill.id}/SKILL.md`);
  let config = 'web_search = "disabled"\n'
    + 'cli_auth_credentials_store = "file"\n'
    + 'chatgpt_base_url = "https://chatgpt.com/backend-api/"\n'
    + (capable || spec.harness.model ? `model = ${JSON.stringify(model)}\nmodel_reasoning_effort = ${JSON.stringify(effort)}\n` : '')
    + '[analytics]\nenabled = false\n'
    + '[feedback]\nenabled = false\n'
    + '[otel]\nexporter = "none"\nmetrics_exporter = "none"\ntrace_exporter = "none"\nlog_user_prompt = false\n'
    + '[features]\napps = false\nmemories = false\nchronicle = false\nplugins = false\nremote_plugin = false\n'
    + 'hooks = false\nexternal_agent_memory_import = false\nskill_search = false\nskill_mcp_dependency_install = false\n'
    + '[memories]\nuse_memories = false\ngenerate_memories = false\n'
    + '[projects."/output"]\ntrust_level = "trusted"\n';
  if (capable) {
    config += '\n[mcp_servers.codex_app]\ncommand = "/opt/pdf/bin/python"\nargs = ["/opt/blackbox/runtime_mcp.py"]\nstartup_timeout_sec = 30\n'
      + 'env = { HTTPS_PROXY = "http://127.0.0.1:18080", HTTP_PROXY = "http://127.0.0.1:18080", https_proxy = "http://127.0.0.1:18080", http_proxy = "http://127.0.0.1:18080", SSL_CERT_FILE = "/gateway/ca.pem", REQUESTS_CA_BUNDLE = "/gateway/ca.pem", HOME = "/run/codex-home", PYTHONIOENCODING = "utf-8" }\n';
    for (const name of BUILTINS) config += `\n[[skills.config]]\npath = "/opt/blackbox/skills/${name}/SKILL.md"\nenabled = true\n`;
  }
  for (const path of selectedSkills) config += `\n[[skills.config]]\npath = ${JSON.stringify(path)}\nenabled = true\n`;
  return config;
}

async function filesAt(root) {
  const files = [];
  async function visit(dir, prefix = '') {
    for (const name of (await readdir(dir)).sort()) {
      const p = join(dir, name), relative = prefix ? `${prefix}/${name}` : name;
      const meta = await lstat(p);
      if (meta.isSymbolicLink()) throw new Error('Snapshot symlinks are forbidden');
      if (meta.isDirectory()) await visit(p, relative);
      else if (meta.isFile()) {
        const hash = createHash('sha256');
        for await (const chunk of createReadStream(p)) hash.update(chunk);
        files.push({path: relative, sha256: hash.digest('hex')});
      }
      else throw new Error('Snapshot special files are forbidden');
    }
  }
  if ((await lstat(root)).isSymbolicLink() || (await realpath(root)) !== resolve(root)) throw new Error('Unsafe snapshot root');
  await visit(root);
  return files.sort((a, b) => a.path < b.path ? -1 : a.path > b.path ? 1 : 0);
}

function sameFiles(actual, expected) {
  function normalize(items) {
    if (!Array.isArray(items)) return null;
    const paths = new Set();
    const result = [];
    for (const item of items) {
      if (!item || typeof item !== 'object' || Object.keys(item).length !== 2 ||
          typeof item.path !== 'string' || typeof item.sha256 !== 'string' ||
          !/^[a-f0-9]{64}$/.test(item.sha256) || paths.has(item.path)) return null;
      paths.add(item.path);
      result.push({path: item.path, sha256: item.sha256});
    }
    return result.sort((a, b) => a.path < b.path ? -1 : a.path > b.path ? 1 : 0);
  }
  const left = normalize(actual), right = normalize(expected);
  return left !== null && right !== null && JSON.stringify(left) === JSON.stringify(right);
}

export async function validateSnapshots(specPath, spec) {
  const run = dirname(resolve(specPath));
  const expected = [{hostPath: join(run, 'input'), containerPath: '/input', mode: 'ro'},
    {hostPath: join(run, 'output'), containerPath: '/output', mode: 'rw'}];
  if (JSON.stringify(spec.mounts) !== JSON.stringify(expected)) throw new Error('Unapproved file mount');
  for (const directory of [run, join(run, 'input'), join(run, 'output'), join(run, 'state')]) {
    if ((await lstat(directory)).isSymbolicLink() || (await realpath(directory)) !== directory) throw new Error('Unsafe run directory');
  }
  const manifest = JSON.parse(await readFile(join(run, 'manifest.json'), 'utf8'));
  if (!sameFiles(await filesAt(join(run, 'input')), manifest.input)) throw new Error('Input snapshot changed');
  const expectedSkills = [];
  for (const item of manifest.skills) {
    if (!/^(target|helper-[1-9][0-9]*)$/.test(item.id)) throw new Error('Invalid Skill id');
    const source = join(run, 'skills', item.id);
    if (!sameFiles(await filesAt(source), item.files)) throw new Error('Skill snapshot changed');
    expectedSkills.push({id: item.id, source});
  }
  if (JSON.stringify(expectedSkills) !== JSON.stringify(spec.capabilities.skills)) throw new Error('Unapproved Skill mount');
}
