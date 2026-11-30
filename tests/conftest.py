"""pytest 公共配置：隔离数据库，避免测试触碰生产数据。"""

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 必须在导入 db_manager 之前强制设置，避免测试创建/迁移真实数据库。
# 这里不能用 setdefault：外部环境若已有 DB_PATH，测试会直接连到生产库。
_TEST_DB_DIR = tempfile.mkdtemp(prefix="xianyu_auto_reply_tests_")
os.environ["DB_PATH"] = os.path.join(_TEST_DB_DIR, "test.db")
