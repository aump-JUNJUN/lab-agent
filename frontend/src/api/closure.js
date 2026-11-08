import request from '@/utils/request'

/**
 * 闭馆分页列表
 * @param {{page:Number,page_size:Number,lab_id?:Number,date_from?:String,date_to?:String}} params
 */
export function getClosurePageList(params) {
  return request({
    url: '/api/closure/list',
    method: 'get',
    params
  })
}

/**
 * 登记闭馆
 * @param {{lab_id:Number,date:String,reason:String}} data
 */
export function createClosureApi(data) {
  return request({
    url: '/api/closure',
    method: 'post',
    data
  })
}

/**
 * 删除闭馆记录
 */
export function deleteClosureApi(id) {
  return request({
    url: `/api/closure/${id}`,
    method: 'delete'
  })
}
