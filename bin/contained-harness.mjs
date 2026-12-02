#!/usr/bin/env node
import { readFile } from 'node:fs/promises';
import { join } from 'node:path';
import { defaultStateRoot } from '../src/run.mjs';
import { spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { startInteractiveCodex } from '../src/interactive.mjs';

const usage = `Usage:
  isolated-harness codex --workspace <directory> [--skills inherited|none|<skill-dir>]... [--config <config.toml>] [--session <id>] [--environment <name>] [--environment-mode writable|readonly] [--offline] [--no-auto-update] [--harness-version <version>] [--image <image>] [-- <codex CLI args...>]
  isolated-harness image <build|update> [tag] [--codex-version <version|latest>]
  isolated-harness environment <list|inspect|mode|build|prebuild|presets|import|update|verify|remove|prune> ...

Everything after -- is forwarded unchanged to the real Codex CLI in the container.`;
const runnerCommands = new Set(['image', 'environment', 'runtime', 'harness', 'preflight', 'plan', 'run', 'chat']);

function parse(argv) {
  if (argv[0] !== 'codex') throw new Error(usage);
  const options = { skills: [], codexArgs: [] };
  for (let index = 1; index < argv.length; index += 1) {
    const value = argv[index];
    if (value === '--') { options.codexArgs = argv.slice(index + 1); break; }
    if (value === '--workspace') options.workspace = argv[++index];
    else if (value === '--skills') options.skills.push(...(argv[++index] ?? '').split(',').filter(Boolean));
    else if (value === '--config') options.configPath = argv[++index];
    else if (value === '--session') options.sessionId = argv[++index];
    else if (value === '--environment') options.environmentName = argv[++index];
    else if (value === '--environment-mode' && argv[index + 1]) options.environmentMode = argv[++index];
    else if (value === '--runtime') options.runtimeName = argv[++index];
    else if (value === '--runtime-write') options.runtimeWritable = true;
    else if (value === '--image') options.image = argv[++index];
    else if (value === '--offline') options.profile = 'offline';
    else if (value === '--no-auto-update') options.autoUpdate = false;
    else if (value === '--harness-version' && argv[index + 1]) options.harnessVersion = argv[++index];
    else throw new Error(`Unknown isolated-harness option: ${value}\n\n${usage}`);
  }
  if (!options.workspace) throw new Error(usage);
  return options;
}

function delegateToRunner(argv) {
  return new Promise((resolve, reject) => {
    const runnerPath = fileURLToPath(new URL('./harness-runner.mjs', import.meta.url));
    const child = spawn(process.execPath, [runnerPath, ...argv], { stdio: 'inherit' });
    child.once('error', reject);
    child.once('exit', code => resolve(code ?? 1));
  });
}

try {
  const argv = process.argv.slice(2);
  if (runnerCommands.has(argv[0])) process.exitCode = await delegateToRunner(argv);
  else {
    const options = parse(argv);
    if (!options.environmentName && !options.runtimeName && !options.image) {
      try {
        options.environmentName = (await readFile(join(defaultStateRoot(), 'default-environment'), 'utf8')).trim();
      } catch (error) {
        if (error.code !== 'ENOENT') throw error;
      }
    }
    const result = await startInteractiveCodex(options);
    process.exitCode = result.exit.code ?? 1;
  }
} catch (error) {
  console.error(`${error.code ?? 'RUNNER_ERROR'}: ${error.message}`);
  process.exitCode = 1;
}
