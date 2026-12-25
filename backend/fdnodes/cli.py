# -*- coding: utf-8 -*-
"""控制台入口：pip install . 后可用 `fd-nodes` 直接启动服务。

监听地址与端口读取配置（FD_HOST / FD_PORT 环境变量生效）。
"""
import uvicorn

from . import config


def main():
    uvicorn.run("fdnodes.main:app", host=config.HOST,
                port=config.PORT, log_level="info")


if __name__ == "__main__":
    main()