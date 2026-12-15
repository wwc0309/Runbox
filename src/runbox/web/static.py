"""前端静态托管与仅限页面的历史路由回退。"""

from fastapi.responses import FileResponse, HTMLResponse

from runbox.storage.events import Fault


def mount(app, dist):
    """最后注册前端回退，未知 API 和缺失资源不能获得页面。

    Args:
        app: FastAPI。
        dist: 构建产物目录。
    Returns:
        无。
    Raises:
        无主动异常。
    """
    dist = dist.resolve()

    @app.get("/{path:path}", include_in_schema=False)
    def page(path: str):
        """只允许访问构建目录内的普通文件。

        Args:
            path: 相对文件路径。
        Returns:
            静态文件或构建提示页。
        Raises:
            Fault: API 未注册或路径越界。
        """
        if path.split("/")[0].lower() == "api" or "\\" in path or ":" in path:
            raise Fault(404, "接口不存在", "请核对请求地址")
        file = (dist / path).resolve()
        if not file.is_relative_to(dist):
            raise Fault(404, "非法资源路径")
        if file.is_file():
            return FileResponse(file)
        if path.startswith("assets/"):
            raise Fault(404, "静态资源不存在")
        if (dist / "index.html").is_file():
            return FileResponse(dist / "index.html")
        return HTMLResponse('<html lang="zh"><meta charset="utf-8"><p>服务正常。请在 frontend 目录设置 '
                            'VITE_RUNBOX_TRANSPORT=http 后运行 npm run build。</p></html>')
