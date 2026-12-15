"""python -m runbox.cli的进程入口。仅在作为主模块执行时调用自建main并转成退出码；普通导入不启动任务或真实模型请求。"""
from .main import main

if __name__ == "__main__":
    raise SystemExit(main())
