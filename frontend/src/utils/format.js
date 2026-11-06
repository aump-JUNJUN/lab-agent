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
