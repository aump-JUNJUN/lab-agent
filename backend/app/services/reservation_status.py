"""预约状态对学生可见的文案。唯一事实源，列表和概览都从这里取。"""

STATUS_TEXT = {
    0: "待审核",
    1: "已通过",
    2: "已拒绝",
    3: "已取消",
    4: "已过期",
    5: "使用中",
    6: "已完成",
    7: "爽约",
}

STATUS_NEXT_ACTION = {
    0: "等待管理员审核；此状态可取消",
    1: "按预约时段到场，在规定窗口内签到",
    2: "查看拒绝原因；可换时段或换实验室重新预约",
    3: "无需到场；需要时重新预约",
    4: "已错过时段；如仍需要请重新预约",
    5: "正在使用；结束前记得签退",
    6: "本次预约结束，无待办",
    7: "已记爽约；注意未核销爽约次数与限制",
}


def status_text(status: int) -> str:
    return STATUS_TEXT.get(status, "未知状态")


def next_action(status: int) -> str:
    return STATUS_NEXT_ACTION.get(status, "请联系管理员确认")
