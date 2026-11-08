from app.common.enums import Weekday

# 新建实验室 / 存量回填的默认作息（R24、R25）
DEFAULT_OPEN_WEEKDAYS = (
    Weekday.MONDAY,
    Weekday.TUESDAY,
    Weekday.WEDNESDAY,
    Weekday.THURSDAY,
    Weekday.FRIDAY,
    Weekday.SATURDAY,
)
DEFAULT_OPEN_TIME = "08:00"
DEFAULT_CLOSE_TIME = "17:00"

# 培训有效期默认 1 年（前端默认带出，管理员可改）
DEFAULT_TRAINING_VALID_YEARS = 1
