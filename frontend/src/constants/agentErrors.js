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
  // L3.2：刷新后卡未重建、又发普通消息时后端会回此码（完整恢复在 L3.4）
  PENDING_INTERRUPT: '还有待确认的操作，请先处理上方确认或刷新页面',
}

export function agentErrorText(code, fallbackMessage) {
  if (code && AGENT_ERROR_TEXT[code]) return AGENT_ERROR_TEXT[code]
  if (fallbackMessage) return fallbackMessage
  return '请求失败'
}
