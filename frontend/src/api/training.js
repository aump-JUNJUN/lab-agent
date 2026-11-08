import request from '@/utils/request'

/**
 * 我的培训记录（当前登录用户）
 * 三期前端不展示，保留给未来 Agent / 联调使用
 */
export function getMyTrainingList(params) {
  return request({
    url: '/api/training/my',
    method: 'get',
    params
  })
}

/**
 * 培训记录分页（管理员）
 * @param {{page:Number,page_size:Number,user_id?:Number,equipment_id?:Number,status?:String}} params
 */
export function getTrainingPageList(params) {
  return request({
    url: '/api/training/list',
    method: 'get',
    params
  })
}

/**
 * 登记培训
 * @param {{user_id:Number,equipment_id:Number,passed_at:String,expires_at:String,remark?:String|null}} data
 */
export function createTrainingApi(data) {
  return request({
    url: '/api/training',
    method: 'post',
    data
  })
}

/**
 * 修改培训（只能改日期和备注）
 * @param {Number} trainingId
 * @param {{passed_at?:String,expires_at?:String,remark?:String|null}} data
 */
export function updateTrainingApi(trainingId, data) {
  return request({
    url: `/api/training/${trainingId}`,
    method: 'put',
    data
  })
}

/**
 * 删除培训
 */
export function deleteTrainingApi(trainingId) {
  return request({
    url: `/api/training/${trainingId}`,
    method: 'delete'
  })
}
