#!/usr/bin/env python3
"""把指定文件的 CRLF 换成 LF（字节级替换，不动其他内容）。

为什么需要这个脚本：
  从 Windows 同步到 VPS 的 .py / .sh 常带 CRLF。用 `sed -i 's/\\r$//'` 处理是错的——
  sed 的正则里 `\\r` 在部分实现下会匹配到行尾字母 r，于是把最后一个字母一起吃掉：

      import urllib.error        ->  import urllib.erro
      public/json/eth-quarter    ->  public/json/eth-quarte

  这类损坏不报错，只在运行时才炸，或者更糟：mkdir -p 静默建出错误目录。
  本脚本只做字节级替换，不碰其他内容，可以安全地对同一文件重复运行。

用法：
  python scripts/fix_crlf.py file1.py file2.sh
  python scripts/fix_crlf.py --check file1.py     # 只检查，不修改
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description="Convert CRLF to LF byte-wise")
    parser.add_argument("--check", action="store_true", help="只报告，不修改")
    parser.add_argument("files", nargs="+")
    args = parser.parse_args()

    dirty = 0
    for name in args.files:
        path = Path(name)
        if not path.is_file():
            print(f"skip missing: {name}")
            continue
        data = path.read_bytes()
        fixed = data.replace(b"\r\n", b"\n").replace(b"\r", b"")
        if fixed == data:
            print(f"clean: {name}")
            continue
        dirty += 1
        if args.check:
            print(f"CRLF: {name}")
            continue
        path.write_bytes(fixed)
        print(f"fixed CRLF: {name}")

    if args.check and dirty:
        print(f"\n{dirty} file(s) still have CRLF", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
