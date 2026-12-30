#!/usr/bin/env python3
"""小狗网盘入口：无参数开 GUI，--cli 转 CLI。"""
import sys
from drivecore.cli import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
