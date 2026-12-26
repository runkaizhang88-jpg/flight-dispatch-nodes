# -*- coding: utf-8 -*-
"""机型/运行性能表（Step 2）：把魔法系数收敛为可审计的表/常量。

此前 -hw*18、×1.3、ff*1.2 等散落在节点里；现集中到本模块，
便于日后替换为真实 AFM/性能包插值（襟翼/重量/OAT/压力高度四维表）。
当前仍为教学系数，但已"表化"，替换数据源不改节点逻辑。
"""

# 跑道/风修正系数（教学取值，非 AFM）
TAKEOFF_HW_COEF_M_PER_KT = 18      # 顶风每 kt 对起飞距离的折减
LANDING_HW_COEF_M_PER_KT = 12
SURF_FACTOR = {"dry": 1.0, "wet": 1.18, "contaminated": 1.35}
LDA_FACTOR = 0.60                  # 121.195/197 喷气机着陆 ≤60% LDA
WET_MULT = 1.15                    # 湿/污染跑道需用距离放大

# 油量分相因子（爬升/巡航/下降/进近/等待），教学取值
FUEL_PHASE = {
    "climb": 1.25, "cruise": 1.0, "descent": 0.85,
    "approach": 1.1, "alternate": 1.3,   # 备降相(含复飞/进近)
}
# 等待流量相对巡航流量的系数（单独成表，不再 ff*1.2 派生）
HOLDING_FLOW_FACTOR = 1.2
# 最后储备重量相关性查表（预计落地重量/MLW → 流量修正），替代"打折"
RESERVE_WEIGHT_TABLE = [
    (0.0, 1.00), (0.70, 1.00), (0.80, 1.05), (0.90, 1.10), (1.00, 1.15),
]


def ground_time(dist_nm: float, cruise_kt: float, cw_kt: float = 0.0,
                clamp: float = 0.6) -> tuple:
    """地速与航程时间（ETA 与油量共用同一公式，避免两套口径）。

    gs = v − cw（顶风为正）；过大风钳制到 clamp*v 并应由调用方告警。
    """
    gs = cruise_kt - cw_kt
    clamped = gs < cruise_kt * clamp
    if clamped:
        gs = cruise_kt * clamp
    return dist_nm / gs, gs, clamped


def reserve_weight_factor(ldw_ratio: float) -> float:
    """按落地重量/MLW 查表得储备流量修正（阶梯插值，单调不减）。"""
    f = RESERVE_WEIGHT_TABLE[0][1]
    for thr, val in RESERVE_WEIGHT_TABLE:
        if ldw_ratio >= thr:
            f = val
    return f