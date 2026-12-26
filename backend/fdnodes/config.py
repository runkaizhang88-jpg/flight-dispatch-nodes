# -*- coding: utf-8 -*-
"""集中配置：全部可用环境变量覆盖，便于部署与测试。

最低标准与燃油政策参数对齐 CCAR-121 相关条款的**教学简化实现**，
具体条款映射见 services/minima.py 与 nodes/fuel.py 文档字符串。
"""
import os
from pathlib import Path

def _find_repo_root() -> Path:
    """审查修复：pip 安装后 __file__ 在 site-packages，需向上找含 frontend 的仓库根。"""
    p = Path(__file__).resolve()
    for cand in [p, *p.parents]:
        if (cand / "frontend").is_dir():
            return cand
    # 回退到用户可写目录，避免 pip 安装后把 workflows 建到 site-packages/Lib
    return Path(os.getenv("FD_BASE", str(Path.home() / ".fdnodes")))


BASE_DIR = _find_repo_root()

HOST = os.getenv("FD_HOST", "127.0.0.1")
PORT = int(os.getenv("FD_PORT", "8000"))

WEATHER_API_URL = os.getenv(
    "FD_WEATHER_URL", "https://aviationweather.gov/api/data/metar")
WEATHER_CACHE_TTL = int(os.getenv("FD_WEATHER_TTL", "300"))
WEATHER_TIMEOUT = float(os.getenv("FD_WEATHER_TIMEOUT", "6"))

# ---- 运行最低标准（分相，见 minima.py；均为能见度/云底替代值）----
# 起飞最低（无起飞备降场时的演示值）
DEP_VIS_M = int(os.getenv("FD_DEP_VIS", "550"))
DEP_VIS_MED_M = int(os.getenv("FD_DEP_VIS_MED", "1500"))
# 目的地进近（CAT I 参考 RVR 550；系统无 RVR 时以能见度替代并标注）
DEST_VIS_M = int(os.getenv("FD_DEST_VIS", "550"))
DEST_VIS_MED_M = int(os.getenv("FD_DEST_VIS_MED", "1500"))
DEST_VIS_LOW_M = int(os.getenv("FD_DEST_VIS_LOW", "3000"))
DEST_CEIL_FT = int(os.getenv("FD_DEST_CEIL", "200"))
# 备降场最低 = 目的地进近最低 + 增量（121.643 教学简化：+400ft≈120m / +1600m）
ALT_VIS_ADD_M = int(os.getenv("FD_ALT_VIS_ADD", "1600"))
ALT_CEIL_ADD_FT = int(os.getenv("FD_ALT_CEIL_ADD", "400"))
# 侧风限制软/硬限（机型可用 aircraft.xwind_limit_kt 覆盖硬限）
XWIND_SOFT_KT = float(os.getenv("FD_XWIND_SOFT", "25"))
XWIND_HARD_KT = float(os.getenv("FD_XWIND_HARD", "30"))
# 飞行监控滑行段时长（min），滑行油用机型计划值（审查修复：不再硬编码 15）
WATCH_TAXI_MIN = float(os.getenv("FD_WATCH_TAXI_MIN", "15"))
# 起飞最低（121.667 未公布时）：双发/三发及以上
DEP_VIS_TWIN_M = int(os.getenv("FD_DEP_VIS_TWIN", "1600"))
DEP_VIS_TRIPLE_M = int(os.getenv("FD_DEP_VIS_TRIPLE", "800"))
# CAT II 进近最低（低于 CAT I，审查修复方向）
ALT_VIS_CAT2_M = int(os.getenv("FD_ALT_VIS_CAT2", "300"))
ALT_CEIL_CAT2_FT = int(os.getenv("FD_ALT_CEIL_CAT2", "100"))
# CAT II 备降最低（121.643(e)(1)：云高≥90m、VIS/RVR≥1200m）
ALT_CAT2_VIS_M = int(os.getenv("FD_ALT_CAT2_VIS", "1200"))
ALT_CAT2_CEIL_FT = int(os.getenv("FD_ALT_CAT2_CEIL", "300"))
# 备降加档：≥2 套不同跑道进近设施（+800m/+200ft）
ALT_VIS_ADD2_M = int(os.getenv("FD_ALT_VIS_ADD2", "800"))
ALT_CEIL_ADD2_FT = int(os.getenv("FD_ALT_CEIL_ADD2", "200"))
# 着陆尾风限制（kt）
TAILWIND_MAX_KT = float(os.getenv("FD_TAILWIND_MAX", "10"))
# 重心 MAC 运行包线（教学取值，过紧/过松均可配置）
CG_MAC_MIN = float(os.getenv("FD_CG_MAC_MIN", "0.15"))
CG_MAC_MAX = float(os.getenv("FD_CG_MAC_MAX", "0.27"))

# ---- 燃油政策参数（CCAR-121.657/663 教学简化）----
CONTINGENCY_PCT = float(os.getenv("FD_CONTINGENCY_PCT", "10"))   # 航程油 10%
CONTINGENCY_MIN_H = float(os.getenv("FD_CONTINGENCY_MIN_H", "0.25"))  # ≥15min 等待
FINAL_RESERVE_H = float(os.getenv("FD_RESERVE_H", "0.5"))        # 30min 等待
ALT_PHASE_FACTOR = float(os.getenv("FD_ALT_PHASE", "1.3"))       # 备降相(复飞/爬/下/进近)
ALTERNATE_DETOUR = float(os.getenv("FD_ALT_DETOUR", "1.05"))

# 放行单抬头（121.695 签派单要素之一）
OPERATOR = os.getenv("FD_OPERATOR", "DEMO OPS（教学演示运行）")

# 运行地时区偏移（小时），北京默认 +8
TZ_OFFSET_H = float(os.getenv("FD_TZ_OFFSET_H", "8"))

# Step 3：规则/数据版本（进 YAML 前的占位，便于可复现归档）
RULE_VERSION = os.getenv("FD_RULE_VERSION", "ccar121-edu-1.14")
DATA_VERSION = os.getenv("FD_DATA_VERSION", "local-json-2026-12")

# 变更类接口（模板保存/删除）鉴权令牌；空=仅本机开发不鉴权。
# 暴露到局域网/公网前应设置 FD_API_TOKEN。
API_TOKEN = os.getenv("FD_API_TOKEN", "")

WORKFLOW_DIR = Path(os.getenv("FD_WORKFLOWS", str(BASE_DIR / "workflows")))
FRONTEND_DIR = Path(os.getenv("FD_FRONTEND", str(BASE_DIR / "frontend")))