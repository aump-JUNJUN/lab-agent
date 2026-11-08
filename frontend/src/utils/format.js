/**
 * 把预约设备明细数组格式化为展示文本
 * @param {Array<{equipment_id:Number, equipment_name:String|null, quantity:Number}>} items
 * @returns {String}
 */
export function formatEquipmentItems(items) {
  if (!Array.isArray(items) || items.length === 0) return '-'
  return items
    .map((i) => `${i.equipment_name || `设备#${i.equipment_id}`} × ${i.quantity}`)
    .join('、')
}

/**
 * 实验室今日开放文案
 * @param {Object} lab LabResponse
 */
export function labTodayText(lab) {
  if (!lab) return '-'
  if (lab.status !== 1) return '已关闭'
  if (lab.closure_reason_today) return `今日闭馆：${lab.closure_reason_today}`
  if (lab.is_open_today && lab.open_time_today) {
    return `今日开放 ${lab.open_time_today}-${lab.close_time_today}`
  }
  return '今日不开放'
}

/**
 * 今日开放标签颜色
 */
export function labTodayTagType(lab) {
  if (!lab || lab.status !== 1 || lab.closure_reason_today) return 'danger'
  return lab.is_open_today ? 'success' : 'info'
}

/**
 * 日期加一年，处理 2 月 29 日
 * @param {String} date YYYY-MM-DD
 * @returns {String}
 */
export function addOneYear(date) {
  if (!date) return ''
  const [year, month, day] = date.split('-').map(Number)
  const nextYear = year + 1
  const lastDay = new Date(nextYear, month, 0).getDate()
  return `${nextYear}-${String(month).padStart(2, '0')}-${String(Math.min(day, lastDay)).padStart(2, '0')}`
}
