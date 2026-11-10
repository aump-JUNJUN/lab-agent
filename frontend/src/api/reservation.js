import request from '@/utils/request'

/**
 * 创建预约
 */
export function createReservationApi(data) {
  return request({
    url: '/api/reservation',
    method: 'post',
    data
  })
}

/**
 * 查询预约记录
 */
export function getReservationPageList(params) {
  return request({
    url: '/api/reservation/list',
    method: 'get',
    params
  })
}

/**
 * 取消预约
 */
export function cancelReservationApi(id) {
  return request({
    url: `/api/reservation/${id}/cancel`,
    method: 'put'
  })
}

/**
 * 签到。只能签自己的已通过预约
 */
export function checkInReservation(id) {
  return request({
    url: `/api/reservation/${id}/check-in`,
    method: 'put'
  })
}

/**
 * 签退。只能签退自己的使用中预约
 * @param {Number} id
 * @param {{usage_note?: String|null}} [data]
 */
export function checkOutReservation(id, data) {
  return request({
    url: `/api/reservation/${id}/check-out`,
    method: 'put',
    data
  })
}

/**
 * 核销单条爽约
 * @param {Number} id
 * @param {String} reason
 */
export function voidNoShowReservation(id, reason) {
  return request({
    url: `/api/reservation/${id}/void-no-show`,
    method: 'put',
    data: { reason }
  })
}

/**
 * 审核预约
 * @param {Number} id 预约 id
 * @param {Number} status 1-通过 / 2-拒绝
 * @param {String|null} reason 拒绝原因；通过时传 null
 */
export function auditReservationApi(id, status, reason = null) {
  return request({
    url: `/api/reservation/${id}/audit`,
    method: 'put',
    data: { status, reason }
  })
}

/**
 * 可约查询
 * @param {{
 *   date: String,
 *   start_time: String,
 *   end_time: String,
 *   people_count?: Number,
 *   lab_id?: Number,
 *   lab_keywords?: String,
 *   equipment_keywords?: String,
 *   page?: Number,
 *   page_size?: Number
 * }} params
 */
export function getAvailability(params) {
  return request({
    url: '/api/reservation/availability',
    method: 'get',
    params
  })
}
