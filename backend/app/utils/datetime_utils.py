from datetime import datetime


def parse_date(value: str):
    """严格解析 YYYY-MM-DD，非法格式抛 ValueError"""
    parsed = datetime.strptime(value, "%Y-%m-%d").date()
    if parsed.strftime("%Y-%m-%d") != value:
        raise ValueError
    return parsed


def parse_time(value: str):
    """严格解析 HH:MM，非法格式抛 ValueError"""
    parsed = datetime.strptime(value, "%H:%M").time()
    if parsed.strftime("%H:%M") != value:
        raise ValueError
    return parsed


def is_valid_date(value: str) -> bool:
    try:
        parse_date(value)
        return True
    except (TypeError, ValueError):
        return False


def is_valid_time(value: str) -> bool:
    try:
        parse_time(value)
        return True
    except (TypeError, ValueError):
        return False


def today_str() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def current_time_str() -> str:
    return datetime.now().strftime("%H:%M")


def current_datetime() -> datetime:
    return datetime.now()
