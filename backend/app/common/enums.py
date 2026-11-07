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
OCCUPYING_STATUSES = (ReservationStatus.PENDING, ReservationStatus.APPROVED)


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
