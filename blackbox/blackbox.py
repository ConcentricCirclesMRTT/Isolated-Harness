#!/usr/bin/env python3
"""Fresh-session input/output wrapper for Isolated Harness (Python 3.9+)."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import uuid
import hashlib
import tempfile
import fcntl
import contextlib
from datetime import datetime, timezone
from model_dns import resolve_model_hosts
from desktop_network import startup_guard

ROOT = Path(__file__).resolve().parent
COMMIT = '0117bfa5bb37b85454e67b690b4a9a95584854d4'
CLI_VERSION = '0.177.3'
CAPABLE_IMAGE = f'isolated-harness-blackbox:agent-{CLI_VERSION}'
DEFAULT_MODEL = 'gpt-6.3-astra'
DEFAULT_EFFORT = 'xhigh'
EFFORT_CHOICES = [
    {'id': 'low', 'label': '低（low）'},
    {'id': 'medium', 'label': '中（medium）'},
    {'id': 'high', 'label': '高（high）'},
    {'id': 'xhigh', 'label': '很高（xhigh）'},
    {'id': 'max', 'label': '最大（max）'},
    {'id': 'ultra', 'label': 'Ultra（含自动委派）'},
]
MODEL_CHOICES = [
    {'id': 'gpt-6.2-sol', 'label': 'GPT-6.2 Sol'},
    {'id': 'gpt-6.3-astra', 'label': 'GPT-6.3 Astra'},
    {'id': 'gpt-6.2-astra', 'label': 'GPT-6.2 Astra'},
    {'id': 'gpt-6.1-sol', 'label': 'GPT-6.1 Sol'},
    {'id': 'gpt-6-astra', 'label': 'GPT-6 Astra'},
]
PROFILE = 'capable-history-isolated-v1'


def host_state_roots():
    roots = [Path.home() / '.codex', Path.home() / '.agents']
    if os.getenv('CODEX_HOME'):
        roots.append(Path(os.environ['CODEX_HOME']).expanduser())
    return {p.resolve() for p in roots}


def reject_history_source(source):
    if any(overlaps(source, p) for p in host_state_roots()):
        raise ValueError('不能将正常 Codex/Agents 的状态目录作为测试输入。')


def check_directory_root(path):
    if path.is_symlink() or not path.is_dir() or path.resolve() != path:
        raise ValueError(f'目录根含链接或不是独立真实目录：{path}')


def overlaps(a, b):
    return a == b or a in b.parents or b in a.parents


def is_recorded_run(directory):
    """Recognize canonical IDs or renamed records using file metadata only."""
    if directory.is_symlink() or not directory.is_dir():
        return False
    try:
        if str(uuid.UUID(directory.name)) == directory.name:
            return True
    except ValueError:
        pass
    return all((directory / name).is_file() and not (directory / name).is_symlink()
               for name in ('run-spec.json', 'manifest.json'))


def is_curated_step_output(directory):
    """Recognize a manually curated Step output by its layout contract.

    Step outputs can put output-layout.json at the selected root or one level
    below it in a phaseN-moduleN directory. Folder names are user-controlled
    and are not part of the contract.
    """
    if directory.is_symlink() or not directory.is_dir():
        return False

    def has_layout(root):
        layout = root / 'output-layout.json'
        readme = root / 'README.txt'
        if (layout.is_symlink() or not layout.is_file() or
                readme.is_symlink() or not readme.is_file()):
            return False
        try:
            contract = json.loads(layout.read_text(encoding='utf-8'))
        except (OSError, UnicodeError, json.JSONDecodeError):
            return False
        if not isinstance(contract, dict) or contract.get('contract') != 'tower-phase1-output-layout':
            return False
        directories = contract.get('directories')
        if not isinstance(directories, dict):
            return False
        # Require the declared delivery/handoff folders to be direct children
        # that actually exist, rather than trusting arbitrary path strings.
        for key in ('deliveries', 'handoff'):
            name = directories.get(key)
            if (not isinstance(name, str) or not name or Path(name).name != name or
                    not (root / name).is_dir() or (root / name).is_symlink()):
                return False
        return True

    if has_layout(directory):
        return True

    # A Phase1-to-Step2 transfer can also be selected directly. This avoids
    # importing the enclosing package's reports, trials, work files and history.
    handoff = directory / 'step1-step2-handoff.json'
    audit = directory / 'review-export-audit.json'
    try:
        contract = json.loads(handoff.read_text(encoding='utf-8'))
        audit_contract = json.loads(audit.read_text(encoding='utf-8'))
    except (OSError, UnicodeError, json.JSONDecodeError):
        contract = audit_contract = None
    if (isinstance(contract, dict) and
            contract.get('contract') == 'tower-stage1-step2-handoff' and
            isinstance(audit_contract, dict) and
            audit_contract.get('contract') == 'tower-review-export-recovery-audit' and
            (directory / 'sources').is_dir() and not (directory / 'sources').is_symlink() and
            (directory / 'upstream-review').is_dir() and not (directory / 'upstream-review').is_symlink()):
        return True

    module_dirs = [p for p in directory.iterdir()
                   if p.is_dir() and not p.is_symlink() and
                   re.fullmatch(r'phase\d+-module\d+', p.name)]
    return len(module_dirs) == 1 and has_layout(module_dirs[0])


def input_source(path, runs):
    if Path(path).is_symlink():
        raise ValueError('输入根目录不能是符号链接。')
    source = Path(path).resolve(strict=True)
    reject_history_source(source)
    if source == Path.home().resolve() or source == Path(source.anchor):
        raise ValueError('不能将主目录或磁盘根目录作为输入。')
    if overlaps(source, ROOT):
        raise ValueError('输入目录必须与黑盒程序目录分开。')
    recorded_root = source if is_recorded_run(source) else next(
        (parent for parent in source.parents if is_recorded_run(parent)), None)
    if recorded_root is not None:
        # A prior run may live in another archive root/volume. Explicitly
        # selected output is data; its chats, state, logs and input stay out.
        relative = source.relative_to(recorded_root)
        if not relative.parts or relative.parts[0] != 'output':
            raise ValueError(f'输入路径不在允许的成果范围：{source}\n请进入对应测试文件夹并选择 output 或其成果子目录；聊天、state、日志和原输入不会导入。')
    elif overlaps(source, runs):
        if not is_curated_step_output(source):
            raise ValueError(f'输入路径不在允许的成果范围：{source}\n请选择某轮测试的 output、含有效 output-layout.json 的 Step 成果目录，或有效的 step1-result 交接目录；不能选择测试记录总目录、聊天或 state。')
    check_tree(source)
    return source


def check_tree(source):
    if not source.is_dir():
        raise ValueError(f'不是目录：{source}')
    for entry in source.rglob('*'):
        if entry.is_symlink() or not (entry.is_file() or entry.is_dir()):
            raise ValueError(f'目录含符号链接或特殊文件：{entry}')
        if entry.name == 'run-spec.json' and (entry.parent / 'manifest.json').is_file():
            raise ValueError('目录中包含整轮测试记录，请只选择需要的 output。')
        if entry.name == 'auth.json' and entry.is_file():
            raise ValueError('目录中包含 auth.json，请移除登录文件后再选择。')


def file_sha256(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def snapshot(source, target):
    check_tree(source)
    shutil.copytree(source, target, dirs_exist_ok=True, symlinks=True)
    return file_manifest(target)


def file_manifest(root):
    check_tree(root)
    return [{'path': str(p.relative_to(root)), 'sha256': file_sha256(p)}
            for p in sorted(root.rglob('*')) if p.is_file()]


def same_files(actual, expected):
    def normalize(items):
        if not isinstance(items, list):
            return None
        paths = set()
        result = []
        for item in items:
            if (not isinstance(item, dict) or set(item) != {'path', 'sha256'}
                    or not isinstance(item['path'], str) or not isinstance(item['sha256'], str)
                    or len(item['sha256']) != 64 or any(c not in '0123456789abcdef' for c in item['sha256'])
                    or item['path'] in paths):
                return None
            paths.add(item['path'])
            result.append((item['path'], item['sha256']))
        return sorted(result)
    left, right = normalize(actual), normalize(expected)
    return left is not None and right is not None and left == right


def check_resume_home(home):
    """Allow Codex's disposable runtime links only below CODEX_HOME/tmp."""
    temp_dir = home / 'tmp'
    for entry in home.rglob('*'):
        if entry == temp_dir:
            if entry.is_symlink() or not entry.is_dir():
                raise ValueError(f'续聊状态含有不安全的临时目录：{entry}')
            continue
        if temp_dir in entry.parents:
            continue
        if entry.is_symlink() or not (entry.is_file() or entry.is_dir()):
            raise ValueError(f'续聊状态含有符号链接或特殊文件：{entry}')


def is_unstarted_run(run):
    """Restart preparation or an explicit guard failure before Codex was executed."""
    result = run / 'result.json'
    if result.is_symlink() or not result.is_file():
        return False
    try:
        metadata = json.loads(result.read_text(encoding='utf-8'))
        runner_state = run / 'state/runs'
        if not isinstance(metadata, dict) or any(p.name != '.DS_Store' for p in (run / 'output').iterdir()):
            return False
        if runner_state.is_symlink():
            return False
        if not runner_state.exists():
            return metadata.get('status') in ('planned', 'startup_failed')
        home = runner_state / 'interactive/codex-home'
        receipt = runner_state / 'interactive/receipt.json'
        if (home.resolve() != home or receipt.is_symlink() or not receipt.is_file()
                or metadata.get('status') != 'failed'):
            return False
        previous = json.loads(receipt.read_text(encoding='utf-8'))
        expected = {'auth_mount': 78, 'account_route': 79}
        return (previous.get('startupFailure') in expected
                and previous.get('exit', {}).get('code') == expected[previous['startupFailure']]
                and not any((home / 'sessions').rglob('*.jsonl')))
    except (ValueError, OSError):
        return False


def run_mounts(directory):
    return [
        {'hostPath': str(directory / 'input'), 'containerPath': '/input', 'mode': 'ro'},
        {'hostPath': str(directory / 'output'), 'containerPath': '/output', 'mode': 'rw'},
    ]


def snapshot_skills(directory, ids):
    return [{'id': key, 'source': str(directory / 'skills' / key)} for key in ids]


def resume_existing(run_dir, runs_dir, allow_unstarted=False):
    runs = Path(runs_dir).resolve()
    run = Path(run_dir).resolve(strict=True)
    if run.parent != runs:
        raise ValueError('只能继续“测试记录”目录下的单个测试编号文件夹。')
    input_dir, output_dir = run / 'input', run / 'output'
    spec_path, manifest_path = run / 'run-spec.json', run / 'manifest.json'
    state = run / 'state'
    home = state / 'runs' / 'interactive' / 'codex-home'
    for directory in (run, input_dir, output_dir, state):
        check_directory_root(directory)
    if any(path.is_symlink() or not path.is_file() for path in (spec_path, manifest_path)):
        raise ValueError('测试记录缺少 run-spec.json 或 manifest.json。')
    if home.exists():
        check_directory_root(home)
        check_resume_home(home)
    if not (allow_unstarted and is_unstarted_run(run)):
        check_directory_root(home)
        if not (home / 'sessions').is_dir():
            raise ValueError('这轮还没有可恢复的 Codex 对话记录。')
        check_resume_home(home)
        if not any(path.is_file() and path.suffix == '.jsonl' for path in (home / 'sessions').rglob('*')):
            raise ValueError('这轮还没有可恢复的 Codex 对话记录。')
    try:
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        spec = json.loads(spec_path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f'测试记录无法读取：{error}') from error
    if not same_files(file_manifest(input_dir), manifest.get('input')):
        raise ValueError('本轮输入快照与 manifest 不一致，拒绝续聊。')
    skill_ids = []
    for item in manifest.get('skills', []):
        skill_id = item.get('id')
        if not isinstance(skill_id, str) or not re.fullmatch(r'target|helper-[1-9][0-9]*', skill_id) or skill_id in skill_ids:
            raise ValueError(f'manifest 中的 skill id 非法：{skill_id}')
        skill_ids.append(skill_id)
        skill_dir = run / 'skills' / skill_id
        check_directory_root(run / 'skills')
        check_directory_root(skill_dir)
        if not skill_id or not same_files(file_manifest(skill_dir), item.get('files')):
            raise ValueError(f'本轮 skill 快照与 manifest 不一致：{skill_id}')
    if 'target' not in skill_ids:
        raise ValueError('测试记录缺少原始 target Skill。')
    policy = spec.get('capabilities', {})
    if (spec.get('workingDirectory') != '/output'
            or spec.get('isolation', {}).get('profile') != 'offline'
            or spec.get('chat') or not isinstance(policy, dict)
            or policy.get('inherit') != {'skills': False, 'mcps': False, 'plugins': False}
            or policy.get('mcps') or policy.get('plugins')):
        raise ValueError('测试记录的能力配置不符合隔离策略，拒绝续聊。')
    expected_mounts, expected_skills = run_mounts(run), snapshot_skills(run, skill_ids)
    if spec.get('mounts') != expected_mounts or policy.get('skills') != expected_skills:
        # Compare the complete old layout as strings. Never read or mount any
        # path taken from the old record, even if that directory still exists.
        result = run / 'result.json'
        metadata = json.loads(result.read_text(encoding='utf-8')) if result.is_file() and not result.is_symlink() else {}
        saved = metadata.get('runDirectory') if isinstance(metadata, dict) else None
        if (not isinstance(saved, str) or not Path(saved).is_absolute()
                or spec.get('mounts') != run_mounts(Path(saved))
                or policy.get('skills') != snapshot_skills(Path(saved), skill_ids)):
            raise ValueError('输入、输出或 Skill 的挂载与本轮记录不一致，拒绝续聊。')
        spec['mounts'], policy['skills'] = expected_mounts, expected_skills
    return run, spec


@contextlib.contextmanager
def session_lock(run):
    lock_path = run / 'state' / 'interactive.lock'
    lock_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with lock_path.open('a') as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError('这个测试编号的对话仍在运行，不能同时打开第二个窗口。') from error
        yield


def selected_skills(paths, runs, inputs=()):
    selected = []
    for path in paths:
        if Path(path).is_symlink():
            raise ValueError('技能根目录不能是符号链接。')
        skill = Path(path).resolve(strict=True)
        if skill in selected:
            raise ValueError('技能文件夹不得重复选择。')
        for base in host_state_roots():
            if skill == base or skill in base.parents or any((base / name) == skill or (base / name) in skill.parents
                                    for name in ('memories', 'sessions', 'archived_sessions', 'worktrees')):
                raise ValueError('不能从正常 Codex 的记忆、聊天或历史工作树加载技能。')
        check_tree(skill)
        if not (skill / 'SKILL.md').is_file():
            raise ValueError(f'技能目录缺少 SKILL.md：{skill}')
        if overlaps(skill, runs) or any(overlaps(skill, data) for data in inputs):
            raise ValueError('技能目录不得与输入或运行记录目录重叠。')
        selected.append(skill)
    return selected


def write_json_atomic(path, data):
    temporary = path.with_name(f'.{path.name}.{uuid.uuid4()}.tmp')
    try:
        with temporary.open('x', encoding='utf-8') as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def write_latest_output(run):
    pointer = ROOT / '最近一次输出.txt'
    with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=ROOT, delete=False) as temp:
        temp.write(str(run / 'output') + '\n')
    os.replace(temp.name, pointer)


def recover_skill_update(run):
    """Rollback an interrupted multi-file update, only under session_lock."""
    marker = run / 'pending-skill-update.json'
    if not marker.exists():
        return
    if marker.is_symlink():
        raise ValueError('Skill 更新记录含链接，拒绝恢复。')
    change_id = json.loads(marker.read_text())['id']
    if not re.fullmatch(r'[0-9TZ-]+-[a-f0-9]{32}', change_id):
        raise ValueError('Skill 更新编号非法。')
    revision = run / 'skill-updates' / change_id
    check_directory_root(run / 'skill-updates')
    check_directory_root(revision)
    check_directory_root(run / 'skills')
    check_tree(revision)
    before = json.loads((revision / 'before-manifest.json').read_text())
    spec = json.loads((revision / 'before-spec.json').read_text())
    change = json.loads((revision / 'change.json').read_text())
    existing = {item['id'] for item in before['skills']}
    for item in change['added']:
        skill_id = item['id']
        if not re.fullmatch(r'helper-[1-9][0-9]*', skill_id) or skill_id in existing:
            raise ValueError('Skill 更新回滚记录非法。')
        destination = run / 'skills' / skill_id
        if destination.is_symlink():
            raise ValueError('Skill 更新目录含链接。')
        if destination.exists():
            shutil.rmtree(destination)
    write_json_atomic(run / 'manifest.json', before)
    write_json_atomic(run / 'run-spec.json', spec)
    write_json_atomic(revision / 'rolled-back.json', {'reason': 'interrupted-update'})
    marker.unlink()


def add_skills(run, spec, paths):
    """Append immutable snapshots. Caller holds the original run's session lock."""
    sources = selected_skills(paths, run.parent, (run / 'input', run / 'output', run / 'state'))
    if not sources:
        return spec
    manifest = json.loads((run / 'manifest.json').read_text())
    # A changed version at the same source path is allowed as a new snapshot.
    for source in sources:
        files = file_manifest(source)
        if any(item.get('source') == str(source) and same_files(files, item['files']) for item in manifest['skills']):
            raise ValueError(f'这份 Skill 已经在本轮中，无需再次添加：{source}')
    before_spec = json.loads(json.dumps(spec))
    before_manifest = json.loads(json.dumps(manifest))
    spec = json.loads(json.dumps(spec))
    change_id = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ-') + uuid.uuid4().hex
    revisions = run / 'skill-updates'
    revisions.mkdir(exist_ok=True, mode=0o700)
    check_directory_root(revisions)
    revision = revisions / change_id
    revision.mkdir(mode=0o700)
    number = max([int(item['id'][7:]) for item in manifest['skills'] if item['id'].startswith('helper-')] or [0])
    added = []
    for source in sources:
        number += 1
        skill_id = f'helper-{number}'
        if (run / 'skills' / skill_id).exists():
            raise ValueError(f'Skill 快照目录已存在，拒绝覆盖：{skill_id}')
        files = snapshot(source, revision / skill_id)
        manifest['skills'].append({'id': skill_id, 'source': str(source), 'files': files})
        spec['capabilities']['skills'].append({'id': skill_id, 'source': str(run / 'skills' / skill_id)})
        added.append({'id': skill_id, 'source': str(source), 'containerPath': f'/run/codex-home/skills/{skill_id}/SKILL.md'})
    for name, data in [('before-manifest.json', before_manifest), ('before-spec.json', before_spec),
                       ('after-manifest.json', manifest), ('after-spec.json', spec),
                       ('change.json', {'id': change_id, 'added': added})]:
        write_json_atomic(revision / name, data)
    write_json_atomic(run / 'pending-skill-update.json', {'id': change_id})
    try:
        for item in added:
            os.replace(revision / item['id'], run / 'skills' / item['id'])
        write_json_atomic(run / 'manifest.json', manifest)
        write_json_atomic(run / 'run-spec.json', spec)
        (run / 'pending-skill-update.json').unlink()
    except BaseException:
        recover_skill_update(run)
        raise
    print('已追加 Skill 快照；原对话、输入和输出保留。', flush=True)
    for item in added:
        print(f'新增 Skill：{Path(item["source"]).name} → {item["containerPath"]}', flush=True)
    return spec


def prepare(input_dir, task_file, runs_dir, image, target_skill, helper_skills=(), model=DEFAULT_MODEL, effort=DEFAULT_EFFORT, extra_inputs=(), allow_empty_task=False):
    if Path(input_dir).is_symlink() or Path(target_skill).is_symlink():
        raise ValueError('输入和技能根目录不能是符号链接。')
    task = Path(task_file).read_text(encoding='utf-8')
    runs = Path(runs_dir).resolve()
    if ',' in str(runs):
        raise ValueError('运行目录路径不得含逗号（Docker mount 分隔符）。')
    source = input_source(input_dir, runs)
    extras = [input_source(path, runs) for path in extra_inputs]
    sources = [source, *extras]
    if any(overlaps(a, b) for i, a in enumerate(sources) for b in sources[i + 1:]):
        raise ValueError('输入目录重复或互相包含；已经包含的资料不需要再次添加。')
    if extras and (source / '_extra_inputs').exists():
        raise ValueError('主输入含有保留目录 _extra_inputs，请更名或改用一个独立输入文件夹。')
    if not task.strip() and not allow_empty_task:
        raise ValueError('输入必须是目录，任务文件不能为空。')
    selected = selected_skills((target_skill, *helper_skills), runs, sources)
    run = runs / str(uuid.uuid4())
    run.mkdir(parents=True, mode=0o700)
    for name in ('input', 'output', 'state'):
        (run / name).mkdir(mode=0o700)
    (run / 'task.txt').write_text(task, encoding='utf-8')
    manifest = {'input': snapshot(source, run / 'input'), 'skills': []}
    input_sources = [{'id': 'primary', 'source': str(source), 'containerPath': '/input'}]
    if extras:
        index = []
        for number, extra in enumerate(extras, 1):
            key = f'extra-{number}'
            location = f'/input/_extra_inputs/{key}'
            snapshot(extra, run / 'input' / '_extra_inputs' / key)
            input_sources.append({'id': key, 'source': str(extra), 'containerPath': location})
            index.append({'id': key, 'name': extra.name, 'containerPath': location})
        (run / 'input/_extra_inputs/INDEX.json').write_text(json.dumps(index, ensure_ascii=False, indent=2) + '\n')
        manifest['input'] = file_manifest(run / 'input')
    (run / 'input-sources.json').write_text(json.dumps(input_sources, ensure_ascii=False, indent=2) + '\n')
    skills = []
    for index, skill in enumerate(selected):
        skill_id = 'target' if index == 0 else f'helper-{index}'
        destination = run / 'skills' / skill_id
        files = snapshot(skill, destination)
        manifest['skills'].append({'id': skill_id, 'source': str(skill), 'files': files})
        skills.append({'id': skill_id, 'source': str(destination)})
    (run / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n')
    spec = {
        'version': 'v1', 'harness': {'id': 'codex-cli', 'image': image, 'model': model, 'reasoningEffort': effort},
        'workingDirectory': '/output',
        'mounts': run_mounts(run),
        'capabilities': {'inherit': {'skills': False, 'mcps': False, 'plugins': False},
                         'skills': skills, 'mcps': [], 'plugins': []},
        'isolation': {'profile': 'offline'},
        'task': task,
    }
    if image == CAPABLE_IMAGE:
        spec['harness'].update(runtimeProfile=PROFILE, cliVersion=CLI_VERSION)
        runtime = ROOT / 'runtime'
        builtins = sorted((runtime / 'skills').glob('*/SKILL.md'))
        write_json_atomic(run / 'runtime-manifest.json', {
            'profile': PROFILE, 'codex_cli_version': CLI_VERSION,
            'builtin_skills': {p.parent.name: file_sha256(p) for p in builtins},
        })
    (run / 'run-spec.json').write_text(json.dumps(spec, ensure_ascii=False, indent=2) + '\n')
    return run, spec


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input')
    parser.add_argument('--extra-input', action='append', default=[], help='追加本轮输入文件夹，例如 Step1 output；可重复指定')
    parser.add_argument('--task-file')
    parser.add_argument('--interactive', action='store_true', help='打开可连续对话的 Codex CLI；每次启动为新会话')
    parser.add_argument('--skill', action='append', default=[], help='本轮技能目录，可重复指定多个')
    parser.add_argument('--add-skill', action='append', default=[], help='为旧对话追加 Skill 快照，可重复指定；需先退出该轮 Codex')
    parser.add_argument('--resume-run', help='继续指定测试编号中的对话')
    parser.add_argument('--resume-session', help='续聊时直接打开该轮保存的对话 UUID')
    parser.add_argument('--resume-prompt', help='直接打开对话时提交的续跑提示')
    parser.add_argument('--helper-skill', action='append', default=[], help='辅助技能目录，可重复指定')
    parser.add_argument('--runs', default=str(Path.home() / 'Desktop' / '隔离 Skill 测试' / '测试记录'))
    parser.add_argument('--image', help='默认新能力镜像；续聊自动使用该测试记录的原镜像')
    parser.add_argument('--gateway-image', default='isolated-harness-blackbox:gateway-v1')
    parser.add_argument('--model', default=DEFAULT_MODEL)
    parser.add_argument('--reasoning-effort', default=DEFAULT_EFFORT, choices=[item['id'] for item in EFFORT_CHOICES])
    parser.add_argument('--node', default='node')
    parser.add_argument('--plan', action='store_true', help='仅生成快照与配置，不读取授权、不运行模型')
    args = parser.parse_args(argv)
    with contextlib.ExitStack() as locks:
        return execute(args, parser, locks)


def execute(args, parser, locks):
    if args.resume_run and (not args.interactive or args.task_file or args.input or args.extra_input or args.skill or args.helper_skill):
        parser.error('--resume-run 只能单独用于交互续聊，不可同时指定新的输入、skill 或任务文件')
    if (args.resume_session or args.resume_prompt) and not args.resume_run:
        parser.error('--resume-session 和 --resume-prompt 需要 --resume-run')
    if args.add_skill and not args.resume_run:
        parser.error('--add-skill 只能用于 --resume-run；新测试请重复指定 --skill')
    if not args.resume_run and not args.input:
        parser.error('新测试必须指定 --input')
    if not args.resume_run and not args.skill:
        parser.error('新测试必须指定 --skill')
    if not args.task_file and not args.interactive:
        parser.error('自动运行需要 --task-file；对话请用 --interactive')
    if args.resume_run:
        candidate = Path(args.resume_run).resolve(strict=True)
        if candidate.parent != Path(args.runs).resolve():
            raise ValueError('只能继续“测试记录”目录下的单个测试编号文件夹。')
        for directory in (candidate, candidate / 'state'):
            check_directory_root(directory)
        locks.enter_context(session_lock(candidate))
        recover_skill_update(candidate)
        run, spec = resume_existing(args.resume_run, args.runs, allow_unstarted=True)
        starting_prepared = is_unstarted_run(run)
        if args.resume_prompt and not args.resume_session and not starting_prepared:
            parser.error('继续已有对话时，--resume-prompt 需要 --resume-session')
        if args.resume_session:
            try:
                session_id = str(uuid.UUID(args.resume_session))
            except ValueError:
                parser.error('--resume-session 必须是对话 UUID')
            sessions = run / 'state' / 'runs' / 'interactive' / 'codex-home' / 'sessions'
            if not any(sessions.rglob(f'rollout-*-{session_id}.jsonl')):
                parser.error('所选对话 UUID 不属于本轮测试')
        if args.image and args.image != spec.get('harness', {}).get('image'):
            raise ValueError('本轮镜像与所选已保存测试不同，拒绝续聊。')
        args.image = spec['harness']['image']
    else:
        starting_prepared = False
        args.image = args.image or CAPABLE_IMAGE
    if not args.plan:
        if not shutil.which(args.node) or not shutil.which('docker'):
            raise ValueError('真实运行需要 Node.js 20+ 和 Docker；可先用 --plan 检查配置。')
        subprocess.run(['docker', 'info'], check=True, stdout=subprocess.DEVNULL)
        subprocess.run(['docker', 'image', 'inspect', args.image], check=True, stdout=subprocess.DEVNULL)
        subprocess.run(['docker', 'image', 'inspect', args.gateway_image], check=True, stdout=subprocess.DEVNULL)
    if args.resume_run:
        spec = add_skills(run, spec, args.add_skill)
        # The Docker runner independently revalidates this file against the
        # current directory. Publish the validated paths under the session lock.
        spec_path = run / 'run-spec.json'
        if json.loads(spec_path.read_text(encoding='utf-8')) != spec:
            write_json_atomic(spec_path, spec)
    elif args.task_file:
        run, spec = prepare(args.input, args.task_file, args.runs, args.image, args.skill[0], args.skill[1:] + args.helper_skill, args.model, args.reasoning_effort, args.extra_input)
    else:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8') as task:
            task.flush()
            run, spec = prepare(args.input, task.name, args.runs, args.image, args.skill[0], args.skill[1:] + args.helper_skill, args.model, args.reasoning_effort, args.extra_input, allow_empty_task=True)
    if args.interactive and not args.resume_run:
        locks.enter_context(session_lock(run))
    if not args.plan and not args.resume_run:
        image_digest = subprocess.check_output(['docker', 'image', 'inspect', args.image, '--format', '{{.Id}}'], text=True).strip()
        spec['harness']['imageDigest'] = image_digest
        (run / 'run-spec.json').write_text(json.dumps(spec, ensure_ascii=False, indent=2) + '\n')
    metadata = {'status': 'planned', 'upstreamCommit': COMMIT, 'runDirectory': str(run)}
    result_path = run / 'result.json'
    result_path.write_text(json.dumps(metadata, indent=2) + '\n')
    print(str(result_path), flush=True)
    if args.interactive:
        print(f'\n本轮结果保存到：\n{run / "output"}\n\n在 Codex 中直接输入任务；输入文件位于 /input。\n', flush=True)
        sources_file = run / 'input-sources.json'
        if sources_file.is_file():
            for item in json.loads(sources_file.read_text()):
                print(f'输入映射：{item["source"]} → {item["containerPath"]}', flush=True)
        for item in json.loads((run / 'manifest.json').read_text())['skills']:
            print(f'Skill 映射：{Path(item["source"]).name} → /run/codex-home/skills/{item["id"]}/SKILL.md', flush=True)
        if not args.plan:
            write_latest_output(run)
    if args.plan:
        return 0
    env = os.environ.copy()
    env['ISOLATED_HARNESS_STATE_ROOT'] = str(run / 'state')
    env['BLACKBOX_GATEWAY_IMAGE'] = args.gateway_image
    env.pop('BLACKBOX_RESUME_SESSION', None)
    env.pop('BLACKBOX_RESUME_PROMPT', None)
    env.pop('BLACKBOX_INITIAL_PROMPT', None)
    if args.resume_session:
        env['BLACKBOX_RESUME_SESSION'] = session_id
        env['BLACKBOX_RESUME_PROMPT'] = args.resume_prompt or ''
    if args.interactive and not args.resume_run and args.task_file:
        env['BLACKBOX_INITIAL_PROMPT'] = spec['task']
    if args.interactive and starting_prepared:
        env['BLACKBOX_INITIAL_PROMPT'] = args.resume_prompt if args.resume_prompt is not None else spec['task']
    agent_started = False
    try:
        try:
            addresses = resolve_model_hosts(include_docs=True)
            env['BLACKBOX_MODEL_ADDRESSES'] = json.dumps(addresses)
        except (ValueError, OSError) as error:
            metadata.update(status='startup_failed', startupError=str(error), stage='model_dns')
            raise
        try:
            locks.enter_context(startup_guard(args.gateway_image, addresses.get('chatgpt.com', [])))
        except (OSError, ValueError, subprocess.TimeoutExpired) as error:
            metadata.update(status='startup_failed', startupError=str(error), stage='docker_network')
            raise ValueError(f'Docker 网络检查未完成：{error}') from error
        command = [args.node, str(ROOT / 'runner.mjs'), str(run / 'run-spec.json')]
        if args.interactive:
            command.append('--interactive')
            if args.resume_run and not starting_prepared:
                command.append('--resume')
            agent_started = True
            process = subprocess.run(command, env=env)
        else:
            with (run / 'events.jsonl').open('w') as events, (run / 'runner.stderr.log').open('w') as errors:
                agent_started = True
                process = subprocess.run(command, env=env, stdout=events, stderr=errors)
        receipts = list((run / 'state/runs').glob('*/receipt.json'))
        receipt = json.loads(receipts[0].read_text()) if len(receipts) == 1 else {}
        success = process.returncode == 0 and receipt.get('state') == 'completed' and receipt.get('exit', {}).get('code') == 0
        metadata.update(status='completed' if success else 'failed', exit=receipt.get('exit'), runnerExitCode=process.returncode)
        return 0 if success else 1
    finally:
        # Also cover upstream pre-spawn failures outside its cleanup finally.
        for home in (run / 'state/runs').glob('*/codex-home'):
            if args.interactive:
                (home / 'auth.json').unlink(missing_ok=True)
            else:
                shutil.rmtree(home)
        if args.interactive:
            shutil.rmtree(run / 'state' / 'credential-projections', ignore_errors=True)
        if metadata['status'] == 'planned':
            metadata['status'] = 'interrupted_or_failed'
        result_path.write_text(json.dumps(metadata, indent=2) + '\n')
        if args.interactive:
            if agent_started:
                print(f'\n对话已结束。结果文件夹：{run / "output"}', flush=True)
            else:
                print(f'\nCodex 尚未启动，本轮配置和快照已保留。\n可在入口选择“继续已有对话”，选中此测试文件夹重试：\n{run}', flush=True)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        print(f'BLACKBOX_ERROR: {error}', file=sys.stderr)
        sys.exit(1)
