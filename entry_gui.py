"""Windows 打包入口：从包外正常导入，避免 PyInstaller 把 gui.py 当孤立脚本导致相对导入断链。"""

from apple_preserve_data.gui import main

if __name__ == "__main__":
    main()
