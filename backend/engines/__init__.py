"""LiveScope 引擎包。

为什么把这个目录塞进 sys.path
────────────────────────────────────────────────────────────
搬进来的 16 个模块（collector / danmaku / speech / …）是彼此用顶层绝对名
互相 import 的（`from collector import …`、`from storage import …`），这些
import 有的写在函数体内。为了**一行不改**地原样复用，这里把包目录加入
sys.path，让 `import collector` 直接命中本目录下的同名文件。

代价：这几个模块名（collector/danmaku/speech/storage/products/archive…）
在进程内变成"准全局"，因此后端其余代码**不要**再用这些名字建模块。
"""

from __future__ import annotations

import sys
from pathlib import Path

ENGINES_DIR = Path(__file__).resolve().parent
BACKEND_DIR = ENGINES_DIR.parent
for _p in (ENGINES_DIR, BACKEND_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

__all__ = ["ENGINES_DIR", "BACKEND_DIR"]
