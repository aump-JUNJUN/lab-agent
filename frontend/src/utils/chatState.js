/**
 * L3.0 纯状态机：前端页面状态，不发请求、不碰 Vue、不碰 storage。
 *
 * 后端没有 idle / awaiting / resuming 这些名词。后端给的是事实：
 *   SSE interrupt / done.interrupted、/state 的 interrupted|expired、
 *   reason_code（AGENT_DISABLED、WRITE_CHANNEL_NOT_READY…）
 * 本文件把这些事实收成 ChatPhase + card，供 L3.1–L3.5 接副作用时直接消费。
 *
 * 约定：
 * - reduce(state, event) 只返回新对象，不改入参、不 toast、不调 API
 * - 卡片只含公开字段；不含 interrupt_id / args / description
 * - interrupt 帧没有 expires_at → 出卡时 expiresAt 恒为 null；精确时间靠 /state
 * - clearThread 不是常驻字段，只在 INVALID_THREAD_ID 时由 stateFromResponse 带出
 */

/** 页面阶段。名字是前端定的，用来锁输入、画卡、决定能不能点批准。 */
export const ChatPhase = Object.freeze({
  /** 空闲或一轮已正常结束；可输入，无卡 */
  IDLE: 'idle',
  /** 普通消息 SSE 流中；输入锁定，卡保持不动 */
  STREAMING: 'streaming',
  /** 有待确认（或 done(true) 丢帧后的待同步）；输入锁定 */
  AWAITING: 'awaiting',
  /** 正在打 /resume（批准或拒绝）；卡 busy，输入锁定 */
  RESUMING: 'resuming',
  /** 确认已过期；可输入，卡灰掉或已清空 */
  EXPIRED: 'expired',
  /** 写通道未开（WRITE_CHANNEL_NOT_READY）；可只读聊天，无卡 */
  READONLY: 'readonly',
  /** 助手总开关关了（AGENT_DISABLED）；输入锁定，无卡 */
  DISABLED: 'disabled',
  /** 终态错误；可输入，无卡（避免旧卡还能点） */
  ERROR: 'error',
})

/** 初始状态：无卡、无错误码。 */
export function createChatState() {
  return {
    phase: ChatPhase.IDLE,
    card: null,
    errorCode: null,
  }
}

function text(value) {
  return typeof value === 'string' ? value : ''
}

/** 只保留 approve/reject，去重；后端若误带 edit 也滤掉。 */
function normalizeDecisions(value) {
  if (!Array.isArray(value)) return []
  return [...new Set(value.filter((item) => item === 'approve' || item === 'reject'))]
}

/**
 * SSE interrupt 帧 → 确认卡。
 * expiresAt 故意为 null：帧上没有过期时刻，页面先用「15 分钟内有效」文案。
 */
export function cardFromInterrupt(evt) {
  return {
    interruptType: text(evt?.interrupt_type) || 'unknown',
    summary: text(evt?.summary),
    allowedDecisions: normalizeDecisions(evt?.allowed_decisions),
    missingFields: Array.isArray(evt?.missing_fields)
      ? evt.missing_fields.filter((item) => typeof item === 'string' && item.trim())
      : [],
    expiresAt: null,
    expired: false,
    busy: false,
  }
}

/**
 * GET /state 的 data → 确认卡。
 * /state 不返回 missing_fields；expires_at 只在 interrupted=true 时有值。
 */
export function cardFromState(data) {
  return {
    interruptType: text(data?.interrupt_type) || 'unknown',
    summary: text(data?.summary),
    allowedDecisions: normalizeDecisions(data?.allowed_decisions),
    missingFields: [],
    expiresAt: text(data?.expires_at) || null,
    expired: data?.expired === true,
    busy: false,
  }
}

/**
 * 把 /state 完整业务包 { code, message, data } 映射成 chatState。
 * HTTP 仍是 200 时也可能 code=409/422/503，看 data.reason_code。
 *
 * 成功：先判 interrupted，再判 expired（两者不会同时为 true）。
 * INVALID_THREAD_ID 额外带 clearThread=true，由 L3.4 syncState 删掉本地 thread 后丢掉该字段。
 */
export function stateFromResponse(payload) {
  if (!payload || typeof payload.code !== 'number') {
    return {
      phase: ChatPhase.ERROR,
      card: null,
      errorCode: 'STATE_UNAVAILABLE',
    }
  }

  if (payload.code === 200) {
    const data = payload.data && typeof payload.data === 'object' ? payload.data : {}
    if (data.interrupted === true) {
      return {
        phase: ChatPhase.AWAITING,
        card: cardFromState(data),
        errorCode: null,
      }
    }
    if (data.expired === true) {
      // 过期包不带 summary，不建卡
      return {
        phase: ChatPhase.EXPIRED,
        card: null,
        errorCode: null,
      }
    }
    return {
      phase: ChatPhase.IDLE,
      card: null,
      errorCode: null,
    }
  }

  const reason = text(payload.data?.reason_code)
  switch (reason) {
    case 'AGENT_DISABLED':
      return { phase: ChatPhase.DISABLED, card: null, errorCode: reason }
    case 'WRITE_CHANNEL_NOT_READY':
      return { phase: ChatPhase.READONLY, card: null, errorCode: reason }
    case 'INVALID_THREAD_ID':
      return {
        phase: ChatPhase.IDLE,
        card: null,
        errorCode: reason,
        clearThread: true,
      }
    case 'CHECKPOINTER_UNAVAILABLE':
      return { phase: ChatPhase.ERROR, card: null, errorCode: reason }
    default:
      return {
        phase: ChatPhase.ERROR,
        card: null,
        errorCode: reason || 'STATE_UNAVAILABLE',
      }
  }
}

/**
 * 离散动作 → 下一状态。调用方（L3.2+）只喂事件，不再自己 if phase。
 *
 * 动作：
 *   send / interrupt / done / resume_start / resume_failed /
 *   expired / stale / readonly / disabled / error / restore
 *
 * 主路径：idle → streaming → awaiting → resuming → idle
 * done(true) 留卡；done(false) 清卡。第二张卡靠再次 interrupt 整卡替换。
 */
export function reduce(state, event) {
  switch (event?.type) {
    case 'send':
      // 发消息前调用方应已用 isInputLocked 挡过；这里只切阶段
      return { ...state, phase: ChatPhase.STREAMING, errorCode: null }

    case 'interrupt':
      // 新卡直接替换旧卡，不保留上一张
      return {
        ...state,
        phase: ChatPhase.AWAITING,
        card: cardFromInterrupt(event),
        errorCode: null,
      }

    case 'done':
      if (event.interrupted === true) {
        return {
          ...state,
          phase: ChatPhase.AWAITING,
          // 正常：卡已由 interrupt 建好，这里只清 busy
          // 异常：丢了 interrupt 帧 → card=null 的 awaiting，L3.4 用 /state 补
          card: state.card ? { ...state.card, busy: false } : null,
          errorCode: null,
        }
      }
      // 普通完成或恢复完成：必须清卡，避免旧确认残留
      return {
        ...state,
        phase: ChatPhase.IDLE,
        card: null,
        errorCode: null,
      }

    case 'resume_start':
      // 用户点了批准/拒绝，请求发出前
      return {
        ...state,
        phase: ChatPhase.RESUMING,
        card: state.card ? { ...state.card, busy: true } : null,
        errorCode: null,
      }

    case 'resume_failed':
      // 有卡：还能再点（如 THREAD_BUSY）；无卡：进 error，避免「输入恢复但还能点幽灵卡」
      return {
        ...state,
        phase: state.card ? ChatPhase.AWAITING : ChatPhase.ERROR,
        card: state.card ? { ...state.card, busy: false } : null,
        errorCode: event.code || null,
      }

    case 'expired':
      // 保留卡做灰态展示；按钮靠 canApprove/canReject 关掉
      return {
        ...state,
        phase: ChatPhase.EXPIRED,
        card: state.card ? { ...state.card, expired: true, busy: false } : null,
        errorCode: null,
      }

    case 'stale':
      // 无 pending / 已被别人处理完
      return { ...state, phase: ChatPhase.IDLE, card: null, errorCode: null }

    case 'readonly':
      return { ...state, phase: ChatPhase.READONLY, card: null, errorCode: null }

    case 'disabled':
      // 保留 code，区分 AGENT_DISABLED / CLIENT_UPGRADE_REQUIRED 文案
      return {
        ...state,
        phase: ChatPhase.DISABLED,
        card: null,
        errorCode: event.code || null,
      }

    case 'error':
      return {
        ...state,
        phase: ChatPhase.ERROR,
        card: null,
        errorCode: event.code || null,
      }

    case 'restore':
      // 刷新后用 /state 整包覆盖，不合并旧 phase/card，避免 clearThread 残留
      return stateFromResponse(event.payload)

    default:
      return state
  }
}

/** 拒绝附言上限，与后端 ResumeDecision.message max_length=200 对齐。 */
export const RESUME_MESSAGE_MAX = 200

/**
 * 构造 /resume 的请求体。
 * - approve 永远不带 message
 * - reject 空附言不带 message 字段
 * - 未知类型/超长返回 null，调用方不得发请求
 */
export function buildResumeDecision(type, message = '') {
  if (type === 'approve') return { type: 'approve' }
  if (type !== 'reject') return null

  const text = typeof message === 'string' ? message.trim() : ''
  if (text.length > RESUME_MESSAGE_MAX) return null

  return text ? { type: 'reject', message: text } : { type: 'reject' }
}

/** 能否点批准：未过期、不 busy、且 allowedDecisions 含 approve。 */
export function canApprove(card) {
  return (
    !!card &&
    card.expired !== true &&
    card.busy !== true &&
    Array.isArray(card.allowedDecisions) &&
    card.allowedDecisions.includes('approve')
  )
}

/**
 * 能否点拒绝：未过期、不 busy 即可。
 * 不强制 allowedDecisions 含 reject——拒绝是兜底，避免用户被卡死。
 */
export function canReject(card) {
  return !!card && card.expired !== true && card.busy !== true
}

/**
 * 输入框是否该锁。
 * streaming / awaiting / resuming / disabled / loading 锁；
 * idle / expired / readonly / error 不锁。
 */
export function isInputLocked(phase, loading) {
  return (
    loading === true ||
    phase === ChatPhase.STREAMING ||
    phase === ChatPhase.AWAITING ||
    phase === ChatPhase.RESUMING ||
    phase === ChatPhase.DISABLED
  )
}
