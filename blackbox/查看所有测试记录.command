#!/bin/zsh
cd -- "${0:A:h}" || exit 1
choice=$(osascript -e 'button returned of (display dialog "选择要查看的测试记录位置。" buttons {"本机桌面", "外接硬盘或其他位置"} default button "本机桌面")') || exit 0
if [[ "$choice" == "本机桌面" ]]; then
  records="$HOME/Desktop/隔离 Skill 测试/测试记录"
else
  base=$(osascript -e 'on run argv
return POSIX path of (choose folder with prompt "请选择测试记录所在的硬盘或上级目录" default location (POSIX file "/Volumes"))
end run') || exit 0
  records=$(python3 - "${base%/}" <<'PYTHON'
import sys
from launcher import runs_location
print(runs_location(sys.argv[1]))
PYTHON
) || exit 1
fi
if [[ -d "$records" ]]; then
  open "$records"
else
  print "这个位置还没有测试记录：$records"
  read 'reply?按回车关闭。'
fi
