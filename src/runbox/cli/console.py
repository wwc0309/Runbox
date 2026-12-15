"""启动单实例工作台，或只读重放一个已录制的运行。"""

import argparse
import json
from pathlib import Path


def console_main(argv=None):
    """隔离服务启动和纯读取分支，回放无需模型或通信连接。

    Args:
        argv: 显式参数，默认读取进程参数。
    Returns:
        无。
    Raises:
        OSError: 工作区不可用。
    """
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(required=True, dest="action")
    serve = commands.add_parser("serve")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--workspace", type=Path, default=Path(".runbox-console"))
    read = commands.add_parser("replay")
    read.add_argument("--workspace", type=Path, required=True)
    read.add_argument("--run-id", required=True)
    read.add_argument("--step", type=int)
    args = parser.parse_args(argv)
    if args.action == "serve":
        import uvicorn
        from runbox.server.app import create_app
        uvicorn.run(create_app(args.workspace), host=args.host, port=args.port, workers=1, timeout_graceful_shutdown=3)
    else:
        from runbox.trace.replay import replay
        print(json.dumps(replay(args.workspace, args.run_id, args.step), ensure_ascii=True))


if __name__ == "__main__":
    console_main()
