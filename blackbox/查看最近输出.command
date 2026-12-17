#!/bin/zsh
cd -- "${0:A:h}" || exit 1
if [[ -f 最近一次输出.txt ]]; then
  IFS= read -r result_folder < 最近一次输出.txt
  if [[ -d "$result_folder" && "${result_folder:t}" == output && -f "${result_folder:h}/run-spec.json" ]]; then
    exec open -- "$result_folder"
  fi
  print '上次打开的测试可能改了名字，或硬盘尚未连接。请按测试目录查找。'
fi
exec /bin/zsh ./查看所有测试记录.command
