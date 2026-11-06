import request from '@/utils/request'

/**
 * 分页模糊查询列表
 */
export function getEquipmentPageList(params) {
  return request({
    url: '/api/equipment/list',
    method: 'get',
    params
  })
}

/**
 * 查询某实验室的全部设备（预约弹窗数据源）
 * 后端无不分页接口，实验室设备数量远小于 100，一次拉全；
 * 若单实验室设备超过 100 台，需改为循环翻页或新增后端接口。
 */
export function getLabEquipmentList(labId) {
  return getEquipmentPageList({ page: 1, page_size: 100, lab_id: labId })
}

/**
 * 新增
 */
export function createEquipmentApi(data) {
  return request({
    url: '/api/equipment',
    method: 'post',
    data
  })
}

/**
 * 修改
 */
export function updateEquipmentApi(equipmentId, data) {
  return request({
    url: `/api/equipment/${equipmentId}`,
    method: 'put',
    data
  })
}

/**
 * 删除
 */
export function deleteEquipmentApi(equipmentId) {
  return request({
    url: `/api/equipment/${equipmentId}`,
    method: 'delete'
  })
}
