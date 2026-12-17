#!/usr/bin/env python3
"""Exercise live Docker mounts and gateway denials with a synthetic, empty login."""
import json
import os
from pathlib import Path
import subprocess
import tempfile

from blackbox import CAPABLE_IMAGE, ROOT, prepare


def verify():
    sample = ROOT.parent / 'examples' / 'blackbox'
    with tempfile.TemporaryDirectory(prefix='isolated-harness-check-') as tmp:
        root = Path(tmp).resolve()
        home = root / 'empty-home'
        home.mkdir(mode=0o700)
        (home / 'auth.json').write_text('{}')
        (root / 'outside-answer.txt').write_text('not part of the test')
        run, _ = prepare(sample / 'input', sample / 'task.txt', root / 'runs',
                         CAPABLE_IMAGE, sample / 'skill')
        env = {key: value for key, value in os.environ.items()
               if not key.startswith(('BLACKBOX_', 'ISOLATED_HARNESS_', 'CODEX_', 'OPENAI_'))}
        env['CODEX_HOME'] = str(home)
        result = subprocess.run(['node', str(ROOT / 'runner.mjs'), str(run / 'run-spec.json'), '--probe'],
                                env=env, cwd=ROOT, capture_output=True, text=True)
        report = run / 'output' / 'isolation-check.json'
        if not report.is_file():
            raise SystemExit(result.stderr[-3000:] + result.stdout[-1700:] +
                             '\n无法从本轮 output 读回报告。请先运行 ./build.sh 并检查 Docker 文件共享。')
        checks = json.loads(report.read_text())
        checks['output_visible_on_host'] = True
        checks['no_leftover_auth'] = not any((run / 'state').rglob('auth.json'))
        checks['one_skill_snapshot'] = len(list(run.rglob('SKILL.md'))) == 1
        for key, ok in checks.items():
            print('✓' if ok else '✗', key)
        if result.returncode or not all(checks.values()):
            raise SystemExit(result.stderr[-1500:] + '\n隔离检查未通过。')
        print(f'通过 {len(checks)} 项检查。使用空登录文件，未提交模型任务。')


if __name__ == '__main__':
    verify()
