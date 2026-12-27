# -*- coding: utf-8 -*-
"""带崩溃自动重启的启动器，规避 PyQt5 在部分 Windows 环境初始化时的偶发崩溃。"""
import ctypes
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(sys.executable))
CORE = os.path.join(HERE, "肥猫music", "FeiMaoMusic.exe")


def main():
    for _ in range(10):
        if not os.path.isfile(CORE):
            ctypes.windll.user32.MessageBoxW(
                0, "缺少主程序文件：肥猫music\\FeiMaoMusic.exe", "启动失败", 0x10)
            return 1
        proc = subprocess.run([CORE], cwd=os.path.dirname(CORE))
        if proc.returncode == 0:
            return 0
    ctypes.windll.user32.MessageBoxW(
        0, "软件多次启动失败，请重新双击打开。", "肥猫music", 0x10)
    return 1


if __name__ == "__main__":
    sys.exit(main())
