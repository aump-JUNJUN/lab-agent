// 后端枚举 code ↔ 前端文案的统一字典。
// 修改时请同步 backend/app/common/enums.py，两处必须一致。

// ---- 预约状态（ReservationStatus）----
export const STATUS_MAP = {
  0: { text: '待审核', type: 'warning' },
  1: { text: '已通过', type: 'success' },
  2: { text: '已拒绝', type: 'danger' },
  3: { text: '已取消', type: 'info' },
  4: { text: '已过期', type: 'info' },
  5: { text: '使用中', type: 'primary' },
  6: { text: '已完成', type: 'success' },
  7: { text: '爽约', type: 'danger' }
}

export const statusText = (status) => STATUS_MAP[status]?.text ?? '-'
export const statusTagType = (status) => STATUS_MAP[status]?.type ?? 'info'

// ---- 用途（Purpose）----
export const PURPOSE_MAP = {
  class: '上课',
  graduation: '毕业设计',
  research: '科研实验',
  personal: '个人练习'
}

export const purposeText = (purpose) => PURPOSE_MAP[purpose] ?? '-'

// 与后端 PURPOSES_REQUIRE_COURSE 对齐：这些用途下课程/课题必填
export const COURSE_REQUIRED_PURPOSES = ['class', 'graduation', 'research']

// ---- 实验室占用类型（LabType）----
export const LAB_TYPE_MAP = { shared: '共享', exclusive: '独占' }
export const LAB_TYPE_TAG_TYPE = { shared: 'primary', exclusive: 'warning' }

export const labTypeText = (type) => LAB_TYPE_MAP[type] ?? '-'

// ---- 下拉选项（由字典派生，避免重复维护）----
export const STATUS_OPTIONS = Object.entries(STATUS_MAP).map(([value, { text }]) => ({
  value: Number(value),
  label: text
}))

export const PURPOSE_OPTIONS = Object.entries(PURPOSE_MAP).map(([value, label]) => ({
  value,
  label
}))

export const LAB_TYPE_OPTIONS = Object.entries(LAB_TYPE_MAP).map(([value, label]) => ({
  value,
  label
}))

// ---- 星期（1=周一 ... 7=周日，与后端 isoweekday 一致）----
export const WEEKDAY_MAP = {
  1: '周一',
  2: '周二',
  3: '周三',
  4: '周四',
  5: '周五',
  6: '周六',
  7: '周日'
}

export const weekdayText = (weekday) => WEEKDAY_MAP[weekday] ?? '-'

// ---- 取消来源（CancelSource）----
export const CANCEL_SOURCE_MAP = {
  student: '本人取消',
  closure: '因临时闭馆取消'
}

export const cancelSourceText = (source) => CANCEL_SOURCE_MAP[source] ?? '-'

// ---- 培训状态（TrainingStatus）----
export const TRAINING_STATUS_MAP = {
  not_required: { text: '无需培训', type: 'info' },
  valid: { text: '培训有效', type: 'success' },
  missing: { text: '缺少培训', type: 'danger' },
  expired: { text: '培训过期', type: 'danger' }
}

export const trainingStatusText = (status) => TRAINING_STATUS_MAP[status]?.text ?? '-'
export const trainingStatusTagType = (status) => TRAINING_STATUS_MAP[status]?.type ?? 'info'

// 管理员培训列表的筛选值：missing 不是记录状态，不能作为筛选项
export const TRAINING_FILTER_OPTIONS = [
  { value: 'valid', label: '有效' },
  { value: 'expired', label: '已过期' }
]
