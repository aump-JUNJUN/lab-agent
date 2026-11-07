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
