/**
 * L3.0 会话缓存：只读写 sessionStorage，不判断 ChatPhase、不调 API、不 toast。
 *
 * 刷新后两件事要分开：
 * - 聊天记录（messages）→ 本文件从本地读回来
 * - 确认卡还在不在 → 用这里存的 thread_id 去调 GET /state（L3.4），不是本文件的职责
 *
 * key 按 role:id 隔离，换账号不会读到上一份。
 * messages key 与旧 AIChat.vue 一致（ai-chat-messages:v1:...），旧缓存可直接读；
 * thread key 是新加的（ai-chat-thread:v1:...），没有旧数据可迁。
 *
 * thread_id 只来自服务端 done 帧，前端不自己生成 UUID。
 */

const MESSAGES_PREFIX = 'ai-chat-messages:v1'
const THREAD_PREFIX = 'ai-chat-thread:v1'
/** 与后端 ChatRequest.thread_id / checkpoint_key_for 同一套字符集 */
const THREAD_RE = /^[A-Za-z0-9_-]{1,64}$/

/** 隐私模式或非浏览器环境可能没有 sessionStorage；读返回降级，写静默失败。 */
function getStorage() {
  try {
    return typeof sessionStorage === 'undefined' ? null : sessionStorage
  } catch {
    return null
  }
}

/** 拼进 key 的身份片段；没有 id 就不缓存。 */
function who(user) {
  if (!user || user.id == null) return null
  return `${user.role || 'user'}:${user.id}`
}

/**
 * 当前用户的两条 key。user 无效时返回 null，上层应跳过读写。
 * 例：messages = ai-chat-messages:v1:student:1
 *     thread   = ai-chat-thread:v1:student:1
 */
export function chatKeys(user) {
  const id = who(user)
  if (!id) return null
  return {
    messages: `${MESSAGES_PREFIX}:${id}`,
    thread: `${THREAD_PREFIX}:${id}`,
  }
}

/**
 * 读回本标签页的聊天记录。
 * 只保留 { role, content }；损坏 / 非数组 / 无 storage → 返回 fallback。
 * 不负责确认卡；卡不进 messages 缓存。
 */
export function loadMessages(user, fallback = []) {
  const keys = chatKeys(user)
  const store = getStorage()
  if (!keys || !store) return fallback

  try {
    const raw = store.getItem(keys.messages)
    if (!raw) return fallback
    const cached = JSON.parse(raw)
    if (!Array.isArray(cached)) return fallback
    return cached
      .filter(
        (item) =>
          item &&
          (item.role === 'user' || item.role === 'assistant') &&
          typeof item.content === 'string',
      )
      .map(({ role, content }) => ({ role, content }))
  } catch {
    return fallback
  }
}

/**
 * 写入聊天记录。只落 role/content；空正文、system/tool 角色不存。
 * 过滤后若一条都没有，不写盘（避免写成 [] 把可读的 fallback 冲掉）。
 * 配额满等异常吞掉，不阻塞对话。
 */
export function saveMessages(user, messages) {
  const keys = chatKeys(user)
  const store = getStorage()
  if (!keys || !store || !Array.isArray(messages)) return

  const payload = messages
    .filter((item) => item && (item.role === 'user' || item.role === 'assistant'))
    .filter((item) => typeof item.content === 'string' && item.content.trim())
    .map(({ role, content }) => ({ role, content }))

  // 空内容不落盘：不写 []，避免覆盖后读回空数组而丢掉 fallback。
  if (payload.length === 0) return

  try {
    store.setItem(keys.messages, JSON.stringify(payload))
  } catch {
    // 配额满/隐私模式：不阻塞对话，thread 仍可在内存里用
  }
}

/**
 * 读公开 thread_id。非法或不存在 → null。
 * 有值时，刷新后才能拿去调 /state 问「还停不停着」。
 */
export function loadThreadId(user) {
  const keys = chatKeys(user)
  const store = getStorage()
  if (!keys || !store) return null

  try {
    const raw = store.getItem(keys.thread)
    return typeof raw === 'string' && THREAD_RE.test(raw) ? raw : null
  } catch {
    return null
  }
}

/**
 * 保存公开 thread_id（通常来自 done.thread_id）。
 * 格式不对则不写，也不清旧值；要清走 clearChatSession。
 */
export function saveThreadId(user, threadId) {
  const keys = chatKeys(user)
  const store = getStorage()
  if (!keys || !store) return
  if (typeof threadId !== 'string' || !THREAD_RE.test(threadId)) return

  try {
    store.setItem(keys.thread, threadId)
  } catch {
    // 存不下时 thread 只在内存里有效；刷新后无法 /state 重建卡
  }
}

/**
 * 清掉当前用户的 messages + thread。
 * 用于：新会话、退出登录、/state 返回 INVALID_THREAD_ID（L3.4/L3.5）。
 * 不清 token、不清别的用户 key、不删服务端 checkpoint。
 */
export function clearChatSession(user) {
  const keys = chatKeys(user)
  const store = getStorage()
  if (!keys || !store) return

  try {
    store.removeItem(keys.messages)
    store.removeItem(keys.thread)
  } catch {
    // 忽略
  }
}
