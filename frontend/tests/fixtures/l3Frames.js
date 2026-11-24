// L2.5/L2.7 契约快照：真实公开字段，不含 interrupt_id / args / description。

export const interruptCreate = {
  type: 'interrupt',
  interrupt_type: 'reservation_create',
  summary:
    '请核对预约信息：\n- 实验室：化学实验室\n- 日期：2026-11-25\n- 时段：14:00–16:00\n- 人数：4\n\n确认办理吗？',
  allowed_decisions: ['approve', 'reject'],
}

export const interruptMultiple = {
  type: 'interrupt',
  interrupt_type: 'multiple',
  summary: '本次检测到多个待确认操作，请只保留一个后重新描述。',
  allowed_decisions: ['reject'],
}

export const interruptMissingFields = {
  type: 'interrupt',
  interrupt_type: 'reservation_create',
  summary: '还缺日期和人数。',
  allowed_decisions: ['approve', 'reject'],
  missing_fields: ['date', 'people_count'],
}

export const doneInterrupted = {
  type: 'done',
  thread_id: 't_abc123',
  interrupted: true,
}

export const doneCompleted = {
  type: 'done',
  thread_id: 't_abc123',
  interrupted: false,
}

export const stateInterrupted = {
  code: 200,
  message: '请求成功',
  data: {
    thread_id: 't_abc123',
    interrupted: true,
    expired: false,
    interrupt_type: 'reservation_create',
    summary:
      '请核对预约信息：\n- 实验室：化学实验室\n- 日期：2026-11-25\n- 时段：14:00–16:00\n- 人数：4\n\n确认办理吗？',
    allowed_decisions: ['approve', 'reject'],
    expires_at: '2026-11-24T21:15:00+08:00',
  },
}

export const stateEmpty = {
  code: 200,
  message: '请求成功',
  data: {
    thread_id: 't_abc123',
    interrupted: false,
    expired: false,
    interrupt_type: null,
    summary: '',
    allowed_decisions: [],
    expires_at: null,
  },
}

export const stateExpired = {
  code: 200,
  message: '请求成功',
  data: {
    thread_id: 't_abc123',
    interrupted: false,
    expired: true,
    interrupt_type: null,
    summary: '',
    allowed_decisions: [],
    expires_at: null,
  },
}

export const stateAgentDisabled = {
  code: 409,
  message: '智能助手未启用',
  data: { reason_code: 'AGENT_DISABLED', details: {} },
}

export const stateWriteChannelNotReady = {
  code: 409,
  message: '写操作通道未就绪',
  data: { reason_code: 'WRITE_CHANNEL_NOT_READY', details: {} },
}

export const stateInvalidThread = {
  code: 422,
  message: '会话标识无效',
  data: { reason_code: 'INVALID_THREAD_ID', details: {} },
}

export const stateCheckpointerUnavailable = {
  code: 503,
  message: '会话状态不可用',
  data: { reason_code: 'CHECKPOINTER_UNAVAILABLE', details: {} },
}
