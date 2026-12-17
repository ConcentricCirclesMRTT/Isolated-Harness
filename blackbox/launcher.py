"""macOS single-window launcher; history is restored only for an explicit run."""
from pathlib import Path
import json
import plistlib
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from blackbox import input_source, is_curated_step_output, is_recorded_run, selected_skills, overlaps, check_directory_root, DEFAULT_MODEL, MODEL_CHOICES, DEFAULT_EFFORT, EFFORT_CHOICES, is_unstarted_run

ROOT = Path(__file__).resolve().parent


def folder(prompt, start=None):
    start = str(start or (Path.home() / 'Documents'))
    script = 'on run argv\nreturn POSIX path of (choose folder with prompt (item 1 of argv) default location (POSIX file (item 2 of argv)))\nend run'
    result = subprocess.run(['osascript', '-e', script, prompt, start], text=True, capture_output=True)
    if result.returncode:
        raise KeyboardInterrupt()
    return result.stdout.strip()


def choose_runs_root(resume=False):
    local = Path.home() / 'Desktop' / '隔离 Skill 测试' / '测试记录'
    selected_run = None
    prompt = ('继续测试：可选择硬盘根目录、“隔离 Skill 测试”文件夹、“测试记录”文件夹，或直接选择某轮编号文件夹。'
              if resume else '选择测试记录的位置。已有记录不会移动。')
    script = (f'button returned of (display dialog "{prompt}" '
              'buttons {"本机桌面", "外接硬盘或其他位置"} '
              'default button "本机桌面")')
    result = subprocess.run(['osascript', '-e', script], text=True, capture_output=True)
    if result.returncode:
        raise KeyboardInterrupt()
    if result.stdout.strip() == '本机桌面':
        runs = local
    else:
        location_prompt = ('请选择硬盘根目录、“隔离 Skill 测试”、“测试记录”或某轮编号文件夹'
                           if resume else '请选择硬盘上的存储位置（建议选硬盘根目录）')
        selected = Path(folder(location_prompt, '/Volumes'))
        if selected.is_symlink():
            raise ValueError('存储位置不能是符号链接。')
        selected = selected.resolve(strict=True)
        if resume and is_recorded_run(selected):
            # If the user chooses a specific UUID run folder, use its parent
            # archive instead of appending a second archive path inside it.
            selected_run = selected
            runs = selected.parent
        elif resume and selected.name == 'output' and is_recorded_run(selected.parent):
            selected_run = selected.parent
            runs = selected.parent.parent
        elif resume and selected.name == '测试记录':
            runs = selected
        elif resume and selected.name == '隔离 Skill 测试':
            runs = selected / '测试记录'
        else:
            runs = selected / '隔离 Skill 测试' / '测试记录'
    if resume:
        if not runs.is_dir():
            raise ValueError(f'找不到测试记录目录：{runs}\n继续旧测试时，请选择硬盘根目录、“隔离 Skill 测试”或“测试记录”文件夹，也可以直接选择某轮编号文件夹。')
        return runs, selected_run
    else:
        runs.mkdir(parents=True, exist_ok=True)
    return runs


def choose_input_folder(prompt, start, runs):
    while True:
        chosen = Path(folder(prompt, start))
        try:
            if chosen.is_symlink():
                raise ValueError('输入文件夹不能是符号链接。')
            selected = chosen.resolve(strict=True)
            candidate = chosen
            if is_recorded_run(selected):
                candidate = selected / 'output'
                print(f'选择了整轮测试，本轮仅复制其中的成果目录：\n{candidate}\n聊天、state 和日志不会导入。', flush=True)
            source = input_source(candidate, runs.resolve())
            if is_curated_step_output(source):
                print('已识别为 Step 成果/交接目录；本轮只复制所选目录快照，不恢复聊天或 state。', flush=True)
            print(f'本轮已选输入：{source}', flush=True)
            return str(source)
        except (ValueError, OSError) as error:
            message = f'这个输入目录不能使用：\n{chosen}\n\n{error}\n\n请选择本轮资料目录、某轮测试的 output、有效 Step 成果目录或 step1-result 交接目录。'
            result = subprocess.run(['osascript', '-e',
                'on run argv\nreturn button returned of (display dialog (item 1 of argv) buttons {"取消", "重新选择"} default button "重新选择")\nend run',
                message], text=True, capture_output=True)
            if result.returncode or result.stdout.strip() != '重新选择':
                raise KeyboardInterrupt()


def runs_location(path):
    location = Path(path).expanduser()
    if location.is_symlink():
        raise ValueError('存储位置不能是符号链接。')
    location = location.resolve()
    if any(is_recorded_run(parent) for parent in (location, *location.parents)):
        raise ValueError('新测试的保存位置不能选某一轮测试文件夹，请选择“测试记录”或上级目录。')
    if location.name == '测试记录':
        return location
    if location.name == '隔离 Skill 测试':
        return location / '测试记录'
    return location / '隔离 Skill 测试' / '测试记录'


def read_run_summary(path):
    chosen = Path(path)
    if chosen.is_symlink():
        raise ValueError('测试目录不能是符号链接。')
    run = chosen.resolve(strict=True)
    if run.name == 'output' and is_recorded_run(run.parent):
        run = run.parent
    for name in ('manifest.json', 'run-spec.json'):
        if not (run / name).is_file() or (run / name).is_symlink():
            raise ValueError('请选择某轮测试文件夹（里面应有 run-spec.json、manifest.json、output 和 state）。')
    manifest = json.loads((run / 'manifest.json').read_text(encoding='utf-8'))
    if is_unstarted_run(run):
        for directory in (run, run / 'input', run / 'output', run / 'state'):
            check_directory_root(directory)
        return {'run': str(run), 'unstarted': True, 'sessions': [],
                'skills': [f'{Path(item.get("source", item["id"])).name}  →  {item["id"]}' for item in manifest['skills']]}
    home = run / 'state/runs/interactive/codex-home'
    if not (home / 'sessions').is_dir():
        raise ValueError('这轮没有保存可恢复的对话。')
    for directory in (run, run / 'state', run / 'state/runs', home.parent, home, home / 'sessions'):
        check_directory_root(directory)
    sessions = []
    for file in sorted((home / 'sessions').rglob('rollout-*.jsonl')):
        if file.is_symlink():
            raise ValueError('对话记录含符号链接。')
        with file.open(encoding='utf-8') as stream:
            line = stream.readline(262144)
        try:
            record = json.loads(line)
            payload = record.get('payload', {})
            session_id = str(uuid.UUID(payload['id']))
        except (ValueError, KeyError, TypeError):
            continue
        if record.get('type') != 'session_meta' or isinstance(payload.get('source'), dict):
            continue  # Spawned agents are not the user's main conversation.
        if not file.name.endswith(f'-{session_id}.jsonl'):
            continue
        sessions.append({'id': session_id, 'label': f'{payload.get("timestamp", "")[:19]}  ·  {session_id[:8]}'})
    return {'run': str(run), 'skills': [f'{Path(item.get("source", item["id"])).name}  →  {item["id"]}'
                                      for item in manifest['skills']], 'sessions': sessions}


def validate_config(config):
    if config.get('mode') not in ('new', 'resume'):
        raise ValueError('请选择新建测试或继续已有测试。')
    skills = config.get('skills', [])
    task = config.get('task', '')
    if not isinstance(skills, list) or any(not isinstance(item, str) for item in skills) or not isinstance(task, str):
        raise ValueError('配置格式不正确。')
    if not task.strip():
        task = ''
    if config['mode'] == 'resume':
        summary = read_run_summary(config.get('run', ''))
        run = Path(summary['run'])
        selected_skills(skills, run.parent, (run / 'input', run / 'output', run / 'state'))
        session = config.get('session', '')
        if session and session not in [item['id'] for item in summary['sessions']]:
            raise ValueError('请选择这轮已保存的主对话。')
        if task and not session and not summary.get('unstarted'):
            raise ValueError('填写下一步任务时，请先选择要继续的对话。')
        # Do not touch a running conversation, including its credential files.
        from blackbox import session_lock
        check_directory_root(run / 'state')
        with session_lock(run):
            pass
        return {**config, 'run': str(run), 'skills': skills, 'task': task}
    runs = runs_location(config.get('storage', ''))
    model = config.get('model', DEFAULT_MODEL)
    if model not in [item['id'] for item in MODEL_CHOICES]:
        raise ValueError('请选择列表中的模型。')
    effort = config.get('reasoningEffort', DEFAULT_EFFORT)
    if effort not in [item['id'] for item in EFFORT_CHOICES]:
        raise ValueError('请选择列表中的推理强度。')
    inputs = config.get('inputs', [])
    if not inputs:
        raise ValueError('请添加至少一个输入文件夹。')
    sources = []
    for path in inputs:
        chosen = Path(path)
        if chosen.is_symlink():
            raise ValueError('输入目录不能是符号链接。')
        source = chosen.resolve(strict=True)
        if is_recorded_run(source):
            source = source / 'output'
        sources.append(input_source(source, runs))
    if any(overlaps(a, b) for index, a in enumerate(sources) for b in sources[index + 1:]):
        raise ValueError('输入目录重复或互相包含，请移除重复项。')
    if len(sources) > 1 and (sources[0] / '_extra_inputs').exists():
        raise ValueError('主输入含保留目录 _extra_inputs，请换一个独立的主输入。')
    if not skills:
        raise ValueError('请添加至少一个要测试的 Skill 文件夹（里面应有 SKILL.md）。')
    selected_skills(skills, runs, sources)
    return {**config, 'runs': str(runs), 'inputs': [str(source) for source in sources], 'skills': skills, 'task': task, 'model': model, 'reasoningEffort': effort}


def window_config():
    source = ROOT / 'LauncherWindow.swift'
    app = ROOT / '.runtime/BlackboxLauncher.app/Contents'
    binary = app / 'MacOS/blackbox-launcher'
    binary.parent.mkdir(parents=True, exist_ok=True)
    with (app / 'Info.plist').open('wb') as stream:
        plistlib.dump({'CFBundleExecutable': 'blackbox-launcher', 'CFBundleIdentifier': 'local.blackbox.launcher',
                      'CFBundleName': '隔离 Skill 测试', 'CFBundlePackageType': 'APPL',
                      'NSHighResolutionCapable': True}, stream)
    if not binary.is_file() or binary.stat().st_mtime < source.stat().st_mtime:
        temporary = binary.with_name(f'blackbox-launcher-{uuid.uuid4().hex}')
        try:
            print('正在准备配置窗口…', flush=True)
            subprocess.run(['/usr/bin/xcrun', 'swiftc', '-O', str(source), '-o', str(temporary)], check=True)
            os.replace(temporary, binary)
        finally:
            temporary.unlink(missing_ok=True)
    settings = json.dumps({'models': MODEL_CHOICES, 'defaultModel': DEFAULT_MODEL,
                           'efforts': EFFORT_CHOICES, 'defaultEffort': DEFAULT_EFFORT}, ensure_ascii=False)
    result = subprocess.run([str(binary), sys.executable, str(Path(__file__).resolve()), settings], text=True, capture_output=True)
    if result.returncode == 130:
        raise KeyboardInterrupt()
    if result.returncode:
        raise RuntimeError(f'配置窗口无法打开：{result.stderr.strip()}')
    return validate_config(json.loads(result.stdout))


def main():
    config = window_config()
    node = ROOT / '.runtime/node'
    if not node.is_file():
        found = shutil.which('node')
        if not found:
            raise RuntimeError('缺少 Node.js，请先完成环境配置。')
        node = Path(found)
    subprocess.run(['docker', 'info'], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    command = [sys.executable, str(ROOT / 'blackbox.py'), '--interactive', '--node', str(node)]
    if config['mode'] == 'resume':
        run = Path(config['run'])
        command += ['--resume-run', str(run), '--runs', str(run.parent)]
        if config.get('session'):
            command += ['--resume-session', config['session']]
            if config['task']:
                command += ['--resume-prompt', config['task']]
        elif config['task']:
            command += ['--resume-prompt', config['task']]
        for skill in config['skills']:
            command += ['--add-skill', skill]
        print('\n即将打开所选测试，继续使用本轮已保存的输入和 Skill。', flush=True)
        return subprocess.call(command)
    command += ['--runs', config['runs'], '--input', config['inputs'][0], '--model', config.get('model', DEFAULT_MODEL),
                '--reasoning-effort', config.get('reasoningEffort', DEFAULT_EFFORT)]
    for source in config['inputs'][1:]:
        command += ['--extra-input', source]
    for skill in config['skills']:
        command += ['--skill', skill]
    print('\n选择完成，即将打开 Codex。/input 是输入，/output 是本轮输出。', flush=True)
    if not config['task']:
        return subprocess.call(command)
    with tempfile.TemporaryDirectory(prefix='blackbox-task-') as directory:
        task = Path(directory) / 'task.txt'
        task.write_text(config['task'], encoding='utf-8')
        return subprocess.call(command + ['--task-file', str(task)])


if __name__ == '__main__':
    if len(sys.argv) == 2 and sys.argv[1] in ('--validate-config', '--inspect-run'):
        try:
            data = json.load(sys.stdin)
            value = validate_config(data) if sys.argv[1] == '--validate-config' else read_run_summary(data['run'])
            print(json.dumps({'ok': True, 'value': value}, ensure_ascii=False))
        except (ValueError, OSError, KeyError, TypeError) as error:
            print(json.dumps({'ok': False, 'error': str(error)}, ensure_ascii=False))
        raise SystemExit(0)
    try:
        code = main()
    except KeyboardInterrupt:
        print('\n已取消。')
        code = 130
    except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as error:
        print(f'启动失败：{error}')
        code = 1
    input('\n按回车关闭此窗口。')
    raise SystemExit(code)
