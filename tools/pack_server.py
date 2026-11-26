"""打包入口：server.exe（FastAPI + uvicorn）
环境变量（由桌面壳注入）：P2_PROJECT_ROOT / P2_CONFIG / P2_DB_PATH / P2_RULES_PATH / GH_SERVER_PORT
"""
import os

import uvicorn

from server.app import app

if __name__ == "__main__":
    port = int(os.environ.get("GH_SERVER_PORT", "18880"))
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="info")