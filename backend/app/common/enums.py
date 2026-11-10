from enum import Enum, IntEnum


class ReservationStatus(IntEnum):
    """预约状态（与 DB 注释一致）"""

    PENDING = 0  # 待审核
    APPROVED = 1  # 已通过
    REJECTED = 2  # 已拒绝
    CANCELLED = 3  # 已取消
    EXPIRED = 4  # 已过期
    IN_USE = 5  # 使用中
    COMPLETED = 6  # 已完成
    NO_SHOW = 7  # 爽约


# 占位状态：参与占用计算的申请（M2 R10）
OCCUPYING_STATUSES = (
    ReservationStatus.PENDING,
    ReservationStatus.APPROVED,
    ReservationStatus.IN_USE,
)

# 四期第三轮：近 90 天滚动统计，未核销爽约达到 2 次限制新申请
NO_SHOW_LIMIT = 2
NO_SHOW_WINDOW_DAYS = 90


class Purpose(str, Enum):
    """申请用途（字符串枚举，DB 存值本身）"""

    CLASS = "class"  # 上课
    GRADUATION = "graduation"  # 毕业设计
    RESEARCH = "research"  # 科研实验
    PERSONAL = "personal"  # 个人练习


# 必须填写课程/课题的用途（M1 R3）
PURPOSES_REQUIRE_COURSE = (Purpose.CLASS, Purpose.GRADUATION, Purpose.RESEARCH)


class LabType(str, Enum):
    """实验室占用类型（字符串枚举）"""

    SHARED = "shared"  # 共享：按人数累加
    EXCLUSIVE = "exclusive"  # 独占：同时段仅一份有效申请


class Weekday(IntEnum):
    """ISO 星期，与 date.isoweekday() 一致"""

    MONDAY = 1
    TUESDAY = 2
    WEDNESDAY = 3
    THURSDAY = 4
    FRIDAY = 5
    SATURDAY = 6
    SUNDAY = 7


class CancelSource(str, Enum):
    """取消来源（reservations.cancel_source）"""

    STUDENT = "student"  # 学生主动取消
    CLOSURE = "closure"  # 系统因临时闭馆取消


class TrainingStatus(str, Enum):
    """设备培训状态（可约查询 / 我的培训）"""

    NOT_REQUIRED = "not_required"  # 设备不要求培训
    VALID = "valid"  # 有记录覆盖查询日期
    MISSING = "missing"  # 要求培训，但没有任何记录
    EXPIRED = "expired"  # 有记录，但没有一条覆盖查询日期


class ReasonCode(str, Enum):
    """可约查询与创建申请失败共用的原因码"""

    LAB_CLOSED = "LAB_CLOSED"
    LAB_CLOSED_TEMP = "LAB_CLOSED_TEMP"
    LAB_NOT_OPEN_TODAY = "LAB_NOT_OPEN_TODAY"
    TIME_OUT_OF_OPEN_HOURS = "TIME_OUT_OF_OPEN_HOURS"
    CAPACITY_EXCEEDED = "CAPACITY_EXCEEDED"
    LAB_FULL = "LAB_FULL"
    LAB_OCCUPIED = "LAB_OCCUPIED"
    USER_TIME_CONFLICT = "USER_TIME_CONFLICT"
    EQUIPMENT_MAINTENANCE = "EQUIPMENT_MAINTENANCE"
    EQUIPMENT_QUANTITY_NOT_ENOUGH = "EQUIPMENT_QUANTITY_NOT_ENOUGH"
    TRAINING_MISSING = "TRAINING_MISSING"
    TRAINING_EXPIRED = "TRAINING_EXPIRED"
    NO_SHOW_LIMIT = "NO_SHOW_LIMIT"  # 四期第三轮启用
