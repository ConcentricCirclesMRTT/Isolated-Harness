# Isolated Harness · 黑盒测试版

**用同一套工具，独立测试每一份 Skill。** 每轮只带入选中的资料和技能，交付物直接写到本机或外接硬盘。下一轮可以只接收成果，也可以回到原对话接着做。

[安装与使用](blackbox/README.md) · [隔离与存储设计](blackbox/DESIGN.md) · [最小示例](examples/blackbox) · [原版说明 / Upstream CLI](README.upstream.md)

## 一轮测试里有什么

```text
选中的资料  ── 快照 ──►  /input                 只读
选中的技能  ── 快照 ──►  target、helper-1 …     只读
                               │
                     Codex CLI · 独立会话
                               │
本机或硬盘  ◄── 直写 ──  /output                可读写
```

比如有一套图纸要先生成单线、再生成实体、最后打孔。做实体时，选择上一步的成果和这一步需要的图纸。新对话能看到这些文件，用不到上一步的聊天、命令日志和试错记录。要修改同一版实体，就继续原对话，沿用已有输入和输出。

| 需求 | 操作 | 本轮会得到什么 |
| --- | --- | --- |
| 对比两版 Skill | 用相同资料分别新建两轮 | 独立输入快照、新会话、空输出 |
| 把上一步成果交给下一步 | 新建测试，在窗口里选旧轮目录 | 只复制其 `output`，也可以指定成果子目录 |
| 继续返工或追加技能 | 继续已有对话 | 原轮历史、原快照和已有产物，按需新增 Skill |
| 让大文件留在外接盘 | 新建时选择硬盘 | 该轮的输入、技能、状态、输出和清单放在一起 |

## 在 Mac 上开始

准备 Docker Desktop、Python 3.9+、Node.js 20+ 和 Xcode Command Line Tools。启动 Docker Desktop 后执行以下命令。

```sh
git clone --branch blackbox --single-branch https://github.com/ConcentricCirclesMRTT/Isolated-Harness.git
cd Isolated-Harness/blackbox
./build.sh
python3 verify.py
```

首次会下载并构建两张镜像，包含 Codex CLI、FreeCAD、OpenCascade、LibreOffice、Chromium、OCR 和常用 Python / Node 库。请预留足够的 Docker 磁盘空间。`verify.py` 用示例和空登录文件检查真实容器的隔离与输出回写，不提交模型任务。

要开始对话，请先在宿主机登录 Codex，确保有可读的 `auth.json`，然后执行 `open ./打开隔离对话.command`。也可以在访达里双击同名脚本。只想看存储效果，可以先[用 Python 生成示例快照](blackbox/README.md#只看目录结构)。

## 空间省在哪里

- **共用工具。** 可执行程序、科学计算库和通用技能放在 Docker 镜像里，测试记录无需各装一套。
- **每轮保留一份选定 Skill。** 容器只读挂载通过校验的快照，省去技能缓存和会话目录里的重复副本。
- **输出只写一次。** `/output` 就是这一轮磁盘上的 `output` 文件夹，访达可以直接看。续聊沿用同一份文件。
- **新建测试仍会复制所选资料。** 这是为了让源文件后续的修改不影响老测试。相同图纸跨轮会占多份空间，上一轮的整段历史不会跟着复制。选择外接盘后，Docker 镜像和运行内存仍由电脑承担。

## 适用范围

这个分支扩展了 [Isolated Harness 的原始工作区模式](README.upstream.md)，提供独立的 [blackbox](blackbox) 启动入口。原有 CLI、示例和许可证保留在仓库中。图形启动器面向 macOS，命令行依赖 POSIX 文件锁和本地 Linux 容器。

**只运行可信的技能和资料。** 执行容器关闭直连网络，通过单独网关访问受限的模型接口和公开技术文档。容器里的程序能读取临时登录文件，提交给模型的内容会离开电脑。请先了解[信任边界与数据去向](blackbox/DESIGN.md#信任边界)，不要把测试记录、图纸或凭据提交到 GitHub。

本仓库使用 [MIT 许可证](LICENSE)。镜像构建时获取的第三方软件遵循各自的许可。
