/** 聊天框终止级错误码。已知码不使用后端 message。 */

const AGENT_ERROR_TEXT = {
  AUTH_REQUIRED: '登录已失效，请重新登录',
  AUTH_EXPIRED: '登录已失效，请重新登录',
  UPSTREAM_UNAVAILABLE: '实验室服务暂不可用，请稍后重试',
  EMPTY_ANSWER: '这次没能生成回答，请换个问法',
  AGENT_DISABLED: '智能助手暂时关闭，请稍后再试',
  AGENT_RUNTIME_ERROR: '智能助手暂时不可用，请稍后重试',
  AGENT_TOOLS_UNAVAILABLE: '查询工具暂时不可用，请稍后重试',
  AGENT_NOT_READY: '智能助手还没准备好，请稍后再试',
  LLM_UNCONFIGURED: '智能助手还没准备好，请稍后再试',
  // L3.2/L3.3：确认卡与恢复链路错误
  PENDING_INTERRUPT: '还有一次确认没有处理，请先处理上方确认卡',
  NO_PENDING_INTERRUPT: '这次确认已处理或已失效',
  INTERRUPT_EXPIRED: '确认已过期，请重新发起',
  DECISION_NOT_ALLOWED: '暂不支持这个操作，请重新描述需求',
  THREAD_BUSY: '正在处理，请稍候再试',
  INVALID_THREAD_ID: '会话已失效，已开始新会话',
  CHECKPOINTER_UNAVAILABLE: '会话状态暂不可用，请稍后重试',
  // L3.4：/state 与页面降级态
  WRITE_CHANNEL_NOT_READY: '写操作暂未开放，只能查询',
  STATE_UNAVAILABLE: '会话状态暂不可用，请稍后重试',
  // L3.5：写通道全开时旧前端门禁
  CLIENT_UPGRADE_REQUIRED: '页面版本过旧，请刷新后重试',
}

export function agentErrorText(code, fallbackMessage) {
  if (code && AGENT_ERROR_TEXT[code]) return AGENT_ERROR_TEXT[code]
  if (fallbackMessage) return fallbackMessage
  return '请求失败'
}
