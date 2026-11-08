import request from '@/utils/request'

/**
 * 分页模糊查询列表
 */
export function getLabPageList(params) {
  return request({
    url: '/api/lab/list',
    method: 'get',
    params
  })
}

/**
 * 根据ID查询实验室详情
 * @param {Number} lab_id
 * @returns
 */
export function getLab(lab_id) {
  return request({
    url: `/api/lab/${lab_id}`,
    method: 'get'
  })
}

/**
 * 新增
 */
export function createLabApi(data) {
  return request({
    url: '/api/lab',
    method: 'post',
    data
  })
}

/**
 * 修改
 */
export function updateLabApi(labId, data) {
  return request({
    url: `/api/lab/${labId}`,
    method: 'put',
    data
  })
}

/**
 * 删除
 */
export function deleteLabApi(labId) {
  return request({
    url: `/api/lab/${labId}`,
    method: 'delete'
  })
}

/**
 * 查询实验室 7 天作息
 */
export function getLabSchedule(labId) {
  return request({
    url: `/api/lab/${labId}/schedule`,
    method: 'get'
  })
}

/**
 * 保存实验室 7 天作息
 * @param {Number} labId
 * @param {{schedules: Array<{weekday:Number,is_open:Number,open_time:String|null,close_time:String|null}>}} data
 */
export function saveLabSchedule(labId, data) {
  return request({
    url: `/api/lab/${labId}/schedule`,
    method: 'put',
    data
  })
}

/**
 * 查询某实验室某天的开放状态
 * @param {Number} labId
 * @param {String} date YYYY-MM-DD
 */
export function getLabOpenStatus(labId, date) {
  return request({
    url: `/api/lab/${labId}/open-status`,
    method: 'get',
    params: { date }
  })
}
