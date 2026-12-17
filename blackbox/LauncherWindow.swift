import Cocoa

// This window runs on the Mac. Only its explicit selections enter a test.
func label(_ text: String, size: CGFloat = 13, color: NSColor = .labelColor) -> NSTextField {
    let field = NSTextField(wrappingLabelWithString: text)
    field.font = .systemFont(ofSize: size)
    field.textColor = color
    field.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
    return field
}

func row(_ views: [NSView]) -> NSStackView {
    let stack = NSStackView(views: views)
    stack.orientation = .horizontal
    stack.spacing = 8
    stack.alignment = .centerY
    return stack
}

func column(_ views: [NSView], spacing: CGFloat = 9) -> NSStackView {
    let stack = NSStackView(views: views)
    stack.orientation = .vertical
    stack.alignment = .leading
    stack.spacing = spacing
    return stack
}

func button(_ title: String, _ target: AnyObject, _ action: Selector) -> NSButton {
    let result = NSButton(title: title, target: target, action: action)
    result.bezelStyle = .rounded
    return result
}

final class FolderList: NSView, NSTableViewDataSource, NSTableViewDelegate {
    var paths: [String] = [] { didSet { table.reloadData() } }
    var kind: String
    var start: String
    var isInput: Bool
    let table = NSTableView()

    init(title: String, hint: String, kind: String, start: String, isInput: Bool = false) {
        self.kind = kind
        self.start = start
        self.isInput = isInput
        super.init(frame: .zero)
        let heading = label(title, size: 14)
        heading.font = .boldSystemFont(ofSize: 14)
        let typeColumn = NSTableColumn(identifier: NSUserInterfaceItemIdentifier("type"))
        typeColumn.title = "用途"
        typeColumn.width = 110
        let pathColumn = NSTableColumn(identifier: NSUserInterfaceItemIdentifier("path"))
        pathColumn.title = "文件夹（可多选）"
        pathColumn.minWidth = 480
        table.addTableColumn(typeColumn)
        table.addTableColumn(pathColumn)
        table.columnAutoresizingStyle = .lastColumnOnlyAutoresizingStyle
        table.dataSource = self
        table.delegate = self
        table.rowHeight = 27
        table.allowsMultipleSelection = true
        table.usesAlternatingRowBackgroundColors = true
        let scroll = NSScrollView()
        scroll.documentView = table
        scroll.hasVerticalScroller = true
        scroll.borderType = .bezelBorder
        scroll.heightAnchor.constraint(equalToConstant: 108).isActive = true
        let controls = row([button("添加文件夹…", self, #selector(addFolders)),
                            button("移除所选", self, #selector(removeFolders)),
                            button("上移", self, #selector(folderUp)),
                            button("下移", self, #selector(folderDown))])
        let stack = column([heading, label(hint, size: 11, color: .secondaryLabelColor), scroll, controls], spacing: 6)
        stack.translatesAutoresizingMaskIntoConstraints = false
        addSubview(stack)
        NSLayoutConstraint.activate([
            stack.leadingAnchor.constraint(equalTo: leadingAnchor), stack.trailingAnchor.constraint(equalTo: trailingAnchor),
            stack.topAnchor.constraint(equalTo: topAnchor), stack.bottomAnchor.constraint(equalTo: bottomAnchor),
            scroll.widthAnchor.constraint(equalTo: stack.widthAnchor)
        ])
    }
    required init?(coder: NSCoder) { fatalError("init(coder:) has not been implemented") }
    func numberOfRows(in tableView: NSTableView) -> Int { paths.count }
    func tableView(_ tableView: NSTableView, viewFor tableColumn: NSTableColumn?, row: Int) -> NSView? {
        let isPath = tableColumn?.identifier.rawValue == "path"
        let role = isInput ? (row == 0 ? "主输入 /input" : "追加输入 \(row)") : "Skill \(row + 1)"
        let cell = NSTextField(labelWithString: isPath ? paths[row] : role)
        cell.font = .systemFont(ofSize: 12)
        cell.lineBreakMode = .byTruncatingMiddle
        cell.toolTip = isPath ? paths[row] : role
        return cell
    }
    @objc func addFolders() {
        let panel = NSOpenPanel()
        panel.title = kind
        panel.message = kind + "。按住 Command 可一次选择多个文件夹。"
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.allowsMultipleSelection = true
        panel.canCreateDirectories = false
        panel.directoryURL = URL(fileURLWithPath: start)
        panel.beginSheetModal(for: window!) { [weak self] response in
            guard response == .OK, let self = self else { return }
            for url in panel.urls where !self.paths.contains(url.path) { self.paths.append(url.path) }
        }
    }
    @objc func removeFolders() {
        for index in table.selectedRowIndexes.reversed() { paths.remove(at: index) }
    }
    @objc func folderUp() { move(-1) }
    @objc func folderDown() { move(1) }
    func move(_ offset: Int) {
        let index = table.selectedRow
        guard index >= 0, index + offset >= 0, index + offset < paths.count else { return }
        paths.swapAt(index, index + offset)
        table.selectRowIndexes(IndexSet(integer: index + offset), byExtendingSelection: false)
    }
}

final class Launcher: NSObject, NSApplicationDelegate, NSWindowDelegate {
    let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 940, height: 870),
                          styleMask: [.titled, .closable, .miniaturizable], backing: .buffered, defer: false)
    let mode = NSSegmentedControl(labels: ["新建测试", "继续已有对话 / 添加 Skill"], trackingMode: .selectOne, target: nil, action: nil)
    let storage = NSTextField(string: NSHomeDirectory() + "/Desktop/隔离 Skill 测试/测试记录")
    let run = NSTextField(string: "")
    let previousSkills = label("选择一轮测试后，这里会显示已保存的 Skill。", size: 12, color: .secondaryLabelColor)
    let sessionPicker = NSPopUpButton()
    let modelPicker = NSPopUpButton()
    let modelIDs: [String]
    let effortPicker = NSPopUpButton()
    let effortIDs: [String]
    var sessions: [[String: String]] = []
    var newPanel = NSStackView()
    var resumePanel = NSStackView()
    let task = NSTextView()
    let status = label("", size: 12, color: .systemRed)
    let note = label("", size: 12, color: .secondaryLabelColor)
    var submit = NSButton()
    let python: String
    let script: String
    let inputList: FolderList
    let skillList: FolderList
    let addedList: FolderList

    init(python: String, script: String, settings: [String: Any]) {
        self.python = python
        self.script = script
        let models = settings["models"] as? [[String: String]] ?? [
            ["id": "gpt-6.2-sol", "label": "GPT-6.2 Sol"],
            ["id": "gpt-6.3-astra", "label": "GPT-6.3 Astra"],
            ["id": "gpt-6.2-astra", "label": "GPT-6.2 Astra"]
        ]
        modelIDs = models.compactMap { $0["id"] }
        let efforts = settings["efforts"] as? [[String: String]] ?? [
            ["id": "low", "label": "低（low）"], ["id": "medium", "label": "中（medium）"],
            ["id": "high", "label": "高（high）"], ["id": "xhigh", "label": "很高（xhigh）"],
            ["id": "max", "label": "最大（max）"], ["id": "ultra", "label": "Ultra（含自动委派）"]
        ]
        effortIDs = efforts.compactMap { $0["id"] }
        let skillStart = NSHomeDirectory() + "/Desktop/隔离 Skill 测试/skill"
        inputList = FolderList(title: "输入资料", hint: "第一项映射到 /input，其余依次到 /input/_extra_inputs/extra-1、extra-2…；选择旧测试时只取 output。",
                               kind: "选择本轮输入文件夹", start: ProcessInfo.processInfo.environment["BLACKBOX_INPUT_START"] ?? NSHomeDirectory() + "/Documents", isInput: true)
        skillList = FolderList(title: "本轮 Skill", hint: "每个文件夹里应有 SKILL.md。可添加多个，具体使用顺序由任务决定。PDF / Office 等通用 Skill 已内置。",
                               kind: "选择 Skill 文件夹（包含 SKILL.md）", start: skillStart)
        addedList = FolderList(title: "追加 Skill（可留空）", hint: "原有 Skill 快照全部保留。新增 Skill 仅加入所选这一轮，不影响其他测试。",
                               kind: "选择要加入旧对话的 Skill 文件夹", start: skillStart)
        super.init()
        modelPicker.addItems(withTitles: models.map { $0["label"] ?? $0["id"] ?? "" })
        if let index = modelIDs.firstIndex(of: settings["defaultModel"] as? String ?? "gpt-6.3-astra") {
            modelPicker.selectItem(at: index)
        }
        effortPicker.addItems(withTitles: efforts.map { $0["label"] ?? $0["id"] ?? "" })
        if let index = effortIDs.firstIndex(of: settings["defaultEffort"] as? String ?? "xhigh") {
            effortPicker.selectItem(at: index)
        }
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        let menu = NSMenu()
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "取消配置", action: #selector(cancel), keyEquivalent: "q").target = self
        let appItem = NSMenuItem()
        appItem.submenu = appMenu
        menu.addItem(appItem)
        let editMenu = NSMenu(title: "编辑")
        for (title, action, key) in [("撤销", Selector(("undo:")), "z"), ("剪切", #selector(NSText.cut(_:)), "x"),
                                     ("复制", #selector(NSText.copy(_:)), "c"), ("粘贴", #selector(NSText.paste(_:)), "v"),
                                     ("全选", #selector(NSText.selectAll(_:)), "a")] {
            editMenu.addItem(withTitle: title, action: action, keyEquivalent: key)
        }
        let editItem = NSMenuItem()
        editItem.submenu = editMenu
        menu.addItem(editItem)
        NSApp.mainMenu = menu
        window.title = "隔离 Skill 测试"
        window.delegate = self
        window.isReleasedWhenClosed = false
        window.center()
        let content = window.contentView!
        let title = label("配置本轮测试", size: 23)
        title.font = .boldSystemFont(ofSize: 23)
        mode.selectedSegment = 0
        mode.target = self
        mode.action = #selector(changeMode)
        storage.isEditable = false
        run.isEditable = false
        run.placeholderString = "选择要继续的某一轮测试文件夹"
        let storageRow = row([label("保存位置"), storage, button("选择位置…", self, #selector(chooseStorage))])
        storage.setContentHuggingPriority(.defaultLow, for: .horizontal)
        let modelRow = row([label("模型"), modelPicker, label("推理强度"), effortPicker])
        newPanel = column([storageRow, modelRow, inputList, skillList], spacing: 16)
        for view in [storageRow, modelRow, inputList, skillList] { view.widthAnchor.constraint(equalTo: newPanel.widthAnchor).isActive = true }
        let runRow = row([label("原测试"), run, button("选择测试…", self, #selector(chooseRun))])
        run.setContentHuggingPriority(.defaultLow, for: .horizontal)
        sessionPicker.addItem(withTitle: "请先选择一轮测试")
        let sessionRow = row([label("继续的对话"), sessionPicker])
        resumePanel = column([runRow, previousSkills, sessionRow, addedList], spacing: 14)
        for view in [runRow, previousSkills, sessionRow, addedList] { view.widthAnchor.constraint(equalTo: resumePanel.widthAnchor).isActive = true }
        let taskLabel = label("任务 / 下一步提示词（可选，也可以进入 Codex 后再输入）", size: 14)
        taskLabel.font = .boldSystemFont(ofSize: 14)
        task.isRichText = false
        task.font = .systemFont(ofSize: 13)
        task.textContainerInset = NSSize(width: 9, height: 8)
        task.isAutomaticQuoteSubstitutionEnabled = false
        task.isAutomaticDashSubstitutionEnabled = false
        task.autoresizingMask = [.width]
        task.isHorizontallyResizable = false
        task.textContainer?.widthTracksTextView = true
        let taskScroll = NSScrollView()
        taskScroll.documentView = task
        taskScroll.hasVerticalScroller = true
        taskScroll.borderType = .bezelBorder
        taskScroll.heightAnchor.constraint(equalToConstant: 115).isActive = true
        submit = button("创建测试并打开 Codex", self, #selector(start))
        submit.keyEquivalent = "\r"
        let cancel = button("取消", self, #selector(cancel))
        cancel.keyEquivalent = "\u{1b}"
        let spacer = NSView()
        spacer.setContentHuggingPriority(.defaultLow, for: .horizontal)
        let buttons = row([spacer, cancel, submit])
        let stack = column([title, label("统一选择资料、Skill 和任务。保存到本机或硬盘均使用原有 Docker 黑盒。", size: 12, color: .secondaryLabelColor),
                            mode, newPanel, resumePanel, taskLabel, taskScroll, note, status, buttons], spacing: 12)
        stack.translatesAutoresizingMaskIntoConstraints = false
        content.addSubview(stack)
        resumePanel.heightAnchor.constraint(equalTo: newPanel.heightAnchor).isActive = true
        NSLayoutConstraint.activate([
            stack.leadingAnchor.constraint(equalTo: content.leadingAnchor, constant: 24),
            stack.trailingAnchor.constraint(equalTo: content.trailingAnchor, constant: -24),
            stack.topAnchor.constraint(equalTo: content.topAnchor, constant: 22),
            stack.bottomAnchor.constraint(lessThanOrEqualTo: content.bottomAnchor, constant: -20)
        ])
        for view in [newPanel, resumePanel, taskScroll, note, status, buttons] { view.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true }
        changeMode()
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    @objc func changeMode() {
        let resume = mode.selectedSegment == 1
        newPanel.isHidden = resume
        resumePanel.isHidden = !resume
        submit.title = resume ? "继续原对话" : "创建测试并打开 Codex"
        note.stringValue = resume ? "续聊保留这一轮的历史、输出、原模型和原镜像。请先在原 Codex 输入 /quit；追加 Skill 后仍使用原有输入。" : "新测试使用新会话和空输出，只复制明确选中的资料与 Skill。模型以本窗口选择为准。"
        status.stringValue = ""
    }
    @objc func chooseStorage() {
        let panel = NSOpenPanel()
        panel.title = "选择保存位置"
        panel.message = "可选硬盘根目录、普通文件夹、“隔离 Skill 测试”或“测试记录”；不会移动已有测试。"
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.canCreateDirectories = true
        panel.directoryURL = URL(fileURLWithPath: "/Volumes")
        panel.beginSheetModal(for: window) { [weak self] response in
            if response == .OK, let path = panel.url?.path { self?.storage.stringValue = path }
        }
    }

    func bridge(_ action: String, _ data: [String: Any], completion: @escaping ([String: Any]) -> Void) {
        DispatchQueue.global(qos: .userInitiated).async {
            let process = Process()
            process.executableURL = URL(fileURLWithPath: self.python)
            process.arguments = [self.script, action]
            let input = Pipe(), output = Pipe(), errors = Pipe()
            process.standardInput = input
            process.standardOutput = output
            process.standardError = errors
            var response: [String: Any]
            do {
                try process.run()
                input.fileHandleForWriting.write(try JSONSerialization.data(withJSONObject: data))
                input.fileHandleForWriting.closeFile()
                let bytes = output.fileHandleForReading.readDataToEndOfFile()
                process.waitUntilExit()
                response = (try? JSONSerialization.jsonObject(with: bytes)) as? [String: Any]
                    ?? ["ok": false, "error": "无法读取配置，请重新选择。"]
            } catch { response = ["ok": false, "error": error.localizedDescription] }
            DispatchQueue.main.async { completion(response) }
        }
    }

    @objc func chooseRun() {
        let panel = NSOpenPanel()
        panel.title = "选择要继续的测试"
        panel.message = "请选择具体一轮的文件夹，里面应有 output、state、manifest.json 和 run-spec.json。"
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.directoryURL = URL(fileURLWithPath: "/Volumes")
        panel.beginSheetModal(for: window) { [weak self] result in
            guard result == .OK, let self = self, let path = panel.url?.path else { return }
            self.run.stringValue = ""
            self.sessions = []
            self.sessionPicker.removeAllItems()
            self.status.stringValue = "正在读取这轮的对话和 Skill 清单…"
            self.submit.isEnabled = false
            self.bridge("--inspect-run", ["run": path]) { response in
                self.submit.isEnabled = true
                guard response["ok"] as? Bool == true, let value = response["value"] as? [String: Any] else {
                    self.status.stringValue = response["error"] as? String ?? "无法读取这轮测试。"
                    return
                }
                self.run.stringValue = value["run"] as? String ?? path
                self.previousSkills.stringValue = "已保留 Skill\n" + ((value["skills"] as? [String]) ?? []).joined(separator: "\n")
                self.sessions = value["sessions"] as? [[String: String]] ?? []
                if self.sessions.isEmpty {
                    self.sessionPicker.addItem(withTitle: value["unstarted"] as? Bool == true ? "尚未启动：沿用本轮配置打开 Codex" : "进入 Codex 后选择保存的对话")
                }
                for session in self.sessions { self.sessionPicker.addItem(withTitle: session["label"] ?? session["id"]!) }
                if !self.sessions.isEmpty { self.sessionPicker.selectItem(at: self.sessions.count - 1) }
                self.status.stringValue = ""
            }
        }
    }

    @objc func start() {
        let resume = mode.selectedSegment == 1
        var config: [String: Any] = ["mode": resume ? "resume" : "new", "storage": storage.stringValue,
                                     "inputs": inputList.paths, "skills": resume ? addedList.paths : skillList.paths,
                                     "run": run.stringValue, "task": task.string]
        if resume && sessionPicker.indexOfSelectedItem >= 0 && sessionPicker.indexOfSelectedItem < sessions.count {
            config["session"] = sessions[sessionPicker.indexOfSelectedItem]["id"]
        }
        if !resume && modelPicker.indexOfSelectedItem >= 0 && modelPicker.indexOfSelectedItem < modelIDs.count {
            config["model"] = modelIDs[modelPicker.indexOfSelectedItem]
        }
        if !resume && effortPicker.indexOfSelectedItem >= 0 && effortPicker.indexOfSelectedItem < effortIDs.count {
            config["reasoningEffort"] = effortIDs[effortPicker.indexOfSelectedItem]
        }
        submit.isEnabled = false
        status.textColor = .secondaryLabelColor
        status.stringValue = "正在校验所选目录…"
        bridge("--validate-config", config) { result in
            self.submit.isEnabled = true
            guard result["ok"] as? Bool == true, let value = result["value"] as? [String: Any] else {
                self.status.textColor = .systemRed
                self.status.stringValue = result["error"] as? String ?? "配置无效，请检查。"
                return
            }
            if let bytes = try? JSONSerialization.data(withJSONObject: value) {
                FileHandle.standardOutput.write(bytes)
                FileHandle.standardOutput.write(Data("\n".utf8))
                exit(0)
            }
        }
    }
    @objc func cancel() { exit(130) }
    func windowWillClose(_ notification: Notification) { exit(130) }
}

let app = NSApplication.shared
app.setActivationPolicy(.regular)
let args = CommandLine.arguments
guard args.count >= 3 else { exit(2) }
let settings = args.count > 3 ? (try? JSONSerialization.jsonObject(with: Data(args[3].utf8))) as? [String: Any] : nil
let delegate = Launcher(python: args[1], script: args[2], settings: settings ?? [:])
app.delegate = delegate
app.run()
