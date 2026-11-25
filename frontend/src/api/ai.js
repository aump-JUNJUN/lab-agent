/**
 * AI API 层：普通聊天 / 流式聊天 / 恢复 / 查状态。
 *
 * SSE 解析见 sseParser.js。本文件不判断 ChatPhase、不出卡、不 toast 业务错误。
 * 401 只抛 Error(code=401)；是否 logout 由调用方调 handleUnauthorized。
 * /state 用 fetch 不用 axios，避免 409 被全局拦截器弹 toast。
 */

import { getToken, getUserInfo, logout } from '@/utils/auth'
import { clearChatSession } from '@/utils/chatThread'
import request from '@/utils/request'
import { ElMessage } from 'element-plus'
import router from '@/router'
import { createFrameParser } from '@/utils/sseParser'

const baseURL = import.meta.env.VITE_API_BASE_URL || ''

function authHeaders() {
  const token = getToken()
  return token ? { Authorization: `Bearer ${token}` } : {}
}

function unauthorizedError() {
  const err = new Error('登录已失效，请重新登录')
  err.code = 401
  return err
}

/** 非流式对话（旧入口，保留）。 */
export function chatApi(data) {
  return request({
    url: '/api/ai/chat',
    method: 'post',
    data,
    timeout: 90000,
  })
}

/**
 * 读 SSE：只有收到 done/error 才算正常结束。
 * signal 用于切会话/退出时中止；AbortError 原样抛出。
 */
export async function streamSSE(url, body, onEvent, signal) {
  const res = await fetch(`${baseURL}${url}`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'text/event-stream',
      ...authHeaders(),
    },
    body: JSON.stringify(body),
    signal,
  })

  if (res.status === 401) {
    throw unauthorizedError()
  }

  const contentType = res.headers.get('content-type') || ''
  // 被全局异常收成普通 JSON 时，不能按 SSE 去拆
  if (!res.ok || !res.body || !contentType.includes('text/event-stream')) {
    const payload = await res.json().catch(() => null)
    const err = new Error(payload?.message || '流式接口请求失败')
    if (payload?.code != null) err.code = payload.code
    throw err
  }

  const reader = res.body.getReader()
  const decoder = new TextDecoder('utf-8')
  const parse = createFrameParser(onEvent)
  let terminal = false

  try {
    while (!terminal) {
      const { done, value } = await reader.read()
      // HTTP 流结束不等于 Agent 已完成，必须收到业务结束事件
      if (done) break
      terminal = parse(decoder.decode(value, { stream: true }))
    }
    if (!terminal) {
      throw new Error('响应中断，未收到结束事件，请核对结果后重试')
    }
  } finally {
    // abort 后 cancel/releaseLock 可能抛；不能盖住原来的 AbortError
    try {
      await reader.cancel()
    } catch {
      // 已 abort / 已关闭
    }
    try {
      reader.releaseLock()
    } catch {
      // 已释放
    }
  }
}

/**
 * 普通聊天流。兼容旧调用 chatStreamApi({ messages }, onEvent)。
 * 始终带 client:"l3"；L3.5 起后端用它区分新旧前端，本层不做门禁。
 */
export function chatStreamApi({ messages, threadId } = {}, onEvent, signal) {
  const body = { messages }
  if (threadId) body.thread_id = threadId
  body.client = 'l3'
  return streamSSE('/api/ai/chat/stream', body, onEvent, signal)
}

/**
 * 批准/拒绝。decision 只含 type / message，不带 client（ResumeDecision forbid）。
 */
export function resumeChatApi(threadId, decision, onEvent, signal) {
  return streamSSE(
    `/api/ai/chat/${encodeURIComponent(threadId)}/resume`,
    decision,
    onEvent,
    signal,
  )
}

/**
 * 查会话是否还有待确认。原样返回 {code,message,data}，含 409/422/503 业务包。
 * 不走 axios，避免写通道关时的 409 被全局 toast。
 */
export async function getThreadStateApi(threadId) {
  const res = await fetch(
    `${baseURL}/api/ai/chat/${encodeURIComponent(threadId)}/state`,
    {
      method: 'GET',
      cache: 'no-store',
      headers: {
        Accept: 'application/json',
        ...authHeaders(),
      },
    },
  )

  if (res.status === 401) {
    throw unauthorizedError()
  }

  const payload = await res.json().catch(() => null)
  if (!payload || typeof payload.code !== 'number') {
    const err = new Error('状态接口返回异常')
    err.code = 'STATE_UNAVAILABLE'
    throw err
  }
  return payload
}

/**
 * 与 axios 拦截器一致的 401 收尾。由 L3.2/L3.4 在 abort/清 loading 之后调用。
 */
export function handleUnauthorized() {
  // 先取用户再 logout，否则拼不出 role:id 缓存 key
  const user = getUserInfo()
  clearChatSession(user)
  logout()
  ElMessage.error('登录已失效，请重新登录')
  router.push('/login')
}
