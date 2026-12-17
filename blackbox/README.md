# 黑盒使用手册

[返回项目首页](../README.md) · [隔离与存储设计](DESIGN.md) · [窗口操作说明](使用说明.txt)

## 只看目录结构

在仓库的 `blackbox` 目录打开终端。这个例子只需要 Python 3.9+，不会读取登录凭据、启动 Docker 或调用模型。测试资料是两行虚构库存。

```sh
python3 blackbox.py --plan \
  --input ../examples/blackbox/input \
  --skill ../examples/blackbox/skill \
  --task-file ../examples/blackbox/task.txt \
  --runs "$HOME/BlackboxDemo/测试记录"
```

命令会打印一个 `result.json` 的完整路径。打开它的上级目录，检查 `input/sample.csv`、`skills/target/SKILL.md` 和 `manifest.json`。这时 `output` 为空，状态为 `planned`。示例在真实运行后预期得到 `summary.json`，包含 `{"rows":2,"total":8}`。仅生成快照不会产生这个答案。

## 准备真实运行环境

1. 在普通用户账户下准备 Python 3.9+、Node.js 20+、Docker 和 Git。macOS 图形界面还需要 Swift 编译器和系统自带的 zsh。可用 `xcrun --find swiftc` 检查编译器。请让终端和桌面脚本都能找到 `node`、`python3` 和 `docker`。
2. 在本机启动 Docker，确认 `docker info` 可用。Docker 需要能访问选定的存储位置以及本机临时目录。首次构建会访问软件源，后续各轮共用镜像。
3. 在本目录执行下列命令。验证过程中使用临时目录和空白身份文件，检查完成就清理样例。

```sh
./build.sh
python3 verify.py
```

`build.sh` 以当前用户的 UID 构建执行镜像，并复用已有同名镜像。它不会覆盖旧标签。更改构建依赖时，请使用新的版本标签并保留旧轮所需的镜像。镜像标记和 CLI 版本见 [blackbox.py](blackbox.py) 和 [build.sh](build.sh)。构建脚本不会在宿主机安装 Python 包或 npm 包。

4. 真正调用模型前，使用宿主机 Codex 完成登录。启动器读取 `$CODEX_HOME/auth.json`，未配置 `CODEX_HOME` 时使用 `~/.codex/auth.json`。仅存放在系统钥匙串中的凭据无法通过此文件入口读取。请勿把凭据放进仓库或输入文件夹。
5. 在 macOS 上执行 `open ./打开隔离对话.command`。首次运行会在 `.runtime` 下编译配置窗口。也可在终端直接运行 `./打开隔离对话.command`，以沿用当前 shell 的环境。

## 窗口操作

| 操作 | 方法 |
| --- | --- |
| 新建 | 选择保存位置、模型和推理强度。添加一个或多个资料目录、至少一个含 `SKILL.md` 的技能目录。可以调整顺序。 |
| 发送首条任务 | 填在任务框里，或留空，打开 CLI 后再输入。启动器不会把示例任务拼接到你的输入中。 |
| 查看交付物 | 双击 `查看最近输出.command` 定位最近一次打开的交互轮次。`查看所有测试记录.command` 可以选择本机或外接盘。 |
| 继续 | 先在原窗口退出 Codex，再选「继续已有对话」，选择整轮目录和需要的会话。可以追加 Skill。原有技能、输入和输出保留。 |
| 转交给下一步 | 新建测试，在资料列表选前一轮目录。窗口会自动取其中的 `output`。只需要部分成果时，可直接选其中的子目录。 |

默认选择 `gpt-6.3-astra` 和 `xhigh`。下拉框列出启动器预设值，模型和强度的实际可用性取决于账户、接口和 CLI 版本。若当前账户不支持，用窗口选择可用组合。交互运行会消耗相应的模型用量。

## 本机和外接盘

默认保存到 `~/Desktop/隔离 Skill 测试/测试记录`。窗口选择普通目录或硬盘根目录时，在其下使用 `隔离 Skill 测试/测试记录`。直接选这两级目录时会识别已有结构。每轮只选一个位置，切换新轮的位置不会搬动旧轮，也不会双向同步。

外接盘须保持连接、可写，支持文件锁、原子重命名和 SQLite 的正常读写。Docker Desktop 需要有该目录的文件共享权限。路径允许空格和中文，保存路径中请避免逗号。需要改名时先退出该轮，再整体改名并保留内部结构。恢复时会检查原记录和当前路径的一致性。

**找文件时，以终端打印的「本轮结果保存到」为准。** 容器的 `/output/报告.html` 对应那条路径下的 `报告.html`。CLI 回复中的 `sandbox:` 链接不能代替本机文件路径。写在容器 `/tmp` 的文件不会交付。

## 命令行

以下命令都在本目录执行。`--runs` 直接指向记录总目录。以下示例会使用真实账户。

```sh
python3 blackbox.py --interactive \
  --runs "$HOME/BlackboxDemo/测试记录" \
  --input ../examples/blackbox/input \
  --skill ../examples/blackbox/skill \
  --task-file ../examples/blackbox/task.txt
```

- 省略 `--task-file` 可以进 CLI 后再输入。去掉 `--interactive` 并提供任务文件则单次执行，正常退出后移除临时会话目录，保留产物和执行回执。
- 多份资料用 `--extra-input`，多个技能重复 `--skill`。命令行接力时，直接指定上一轮的 `output` 路径。
- 模型和强度用 `--model` 和 `--reasoning-effort`。完整参数运行 `python3 blackbox.py --help`。
- 续聊时将下例的目录名换成实际测试编号或重命名后的目录名。不需追加技能时，去掉最后一行参数。

```sh
runs="$HOME/BlackboxDemo/测试记录"
python3 blackbox.py --interactive --runs "$runs" \
  --resume-run "$runs/上一轮目录名" \
  --add-skill "$HOME/Skills/另一个技能"
```

续聊要求同一轮只有一个窗口持有写锁。支持指定该轮 `--resume-session` 和 `--resume-prompt`。处于准备阶段或在账号预检阶段明确失败的轮次，可以复用准备好的快照；若已经开始会话，按保存的会话恢复。若要增加图纸等输入，请新建一轮。

## 出错时从哪里查

| 现象 | 先检查 |
| --- | --- |
| Docker 拒绝挂载 | 查看磁盘是否在线、目录是否真实存在、共享权限和路径。无需清空测试记录。 |
| 输入路径被拒绝 | 不要选整个记录总目录、聊天、`state`、凭据或符号链接。命令行请选 `output` 或其子目录。 |
| 提示快照变化 | 对照 `manifest.json` 检查文件，避免手改旧记录。换版测试请选新资料新建一轮。 |
| 账号预检 78 / 79 | 78 表示临时登录不可用，79 表示账号路由预检未通过。先检查宿主登录、DNS 和网关连接，再继续原轮。 |
| 连接中断或 502 | 查看 `result.json`、`network-audit.jsonl` 及对应 `receipt.json`。确认上次是否已经提交，避免重复运行。 |
| SQLite 无法打开 | 先退出占用该轮的窗口，确认磁盘支持写入和文件锁。保留整个 `state`，避免删库后丢失续聊信息。 |

公开版默认不会自动重启 Docker。macOS 用户若需要本机原有的空闲恢复机制，可从终端执行 `BLACKBOX_IDLE_REPAIR=1 ./打开隔离对话.command`。仅当本机可达、Docker Desktop 网络探测符合故障特征且检查时无运行容器等条件成立，才尝试重启一次。重启涉及整个 Docker Desktop，使用共享环境时请保持默认设置。

## 开发验证

```sh
# 在仓库根目录
node --test
cd blackbox
python3 -m unittest discover -q
# macOS 配置界面
xcrun swiftc -typecheck LauncherWindow.swift
# 构建后检查 Docker 文件与网络边界
python3 verify.py
```

单元测试覆盖快照、续聊、追加技能、输入交接、策略、网关与异常路径。真实容器检查使用固定的示例和空登录文件，不能证明某一个真实账户能连接模型，也不能替代业务结果验收。
