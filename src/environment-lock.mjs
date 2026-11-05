import { mkdir, open, readFile, rename, rm, stat } from 'node:fs/promises';
import { randomUUID } from 'node:crypto';
import { join } from 'node:path';
import { RunnerValidationError } from './errors.mjs';

export async function lockEnvironment(name, { stateRoot } = {}) {
  if (!/^[a-z0-9][a-z0-9._-]{0,63}$/.test(name)) throw new RunnerValidationError('ENVIRONMENT_NAME_INVALID', 'Invalid environment name.');
  const directory = join(stateRoot, 'environment-locks');
  await mkdir(directory, { recursive: true, mode: 0o700 });
  const path = join(directory, name + '.lock');
  const token = randomUUID();
  for (let attempt = 0; attempt < 3; attempt++) {
    let file;
    try { file = await open(path, 'wx', 0o600); }
    catch (error) {
      if (error.code !== 'EEXIST') throw error;
      let owner;
      try { owner = JSON.parse(await readFile(path, 'utf8')); } catch {}
      let stale = false;
      if (Number.isInteger(owner?.pid) && owner.pid > 0) {
        try { process.kill(owner.pid, 0); } catch (error) { stale = error.code === 'ESRCH'; }
      } else {
        const info = await stat(path).catch(() => null);
        if (!info) continue;
        stale = Date.now() - info.mtimeMs > 60_000;
      }
      if (stale) {
        const abandoned = path + '.' + randomUUID();
        await rename(path, abandoned).then(() => rm(abandoned, { force: true })).catch(error => { if (error.code !== 'ENOENT') throw error; });
        continue;
      }
      throw new RunnerValidationError('ENVIRONMENT_BUSY', `Environment "${name}" is open for writing or maintenance. Use --environment-mode readonly for another session, or wait for the writer to close.`);
    }
    try { await file.writeFile(JSON.stringify({ pid: process.pid, token, openedAt: new Date().toISOString() })); }
    finally { await file.close(); }
    return async () => {
      const current = await readFile(path, 'utf8').then(JSON.parse).catch(() => null);
      if (current?.token === token) await rm(path, { force: true });
    };
  }
  throw new RunnerValidationError('ENVIRONMENT_BUSY', 'Could not acquire the environment write lease.');
}
