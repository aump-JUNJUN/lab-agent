/**
 * L3.3 发送 + 批准/拒绝：复用 applyEvent，resume 单请求锁；不调 /state。
 */

import { onScopeDispose, reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { getUserInfo } from '@/utils/auth'
import {
  loadMessages,
  saveMessages,
  loadThreadId,
  saveThreadId,
  clearChatSession,
} from '@/utils/chatThread'
import {
  ChatPhase,
  buildResumeDecision,
  canApprove,
  canReject,
  createChatState,
  isInputLocked,
  reduce,
  RESUME_MESSAGE_MAX,
} from '@/utils/chatState'
import { agentErrorText } from '@/constants/agentErrors'
import { chatStreamApi, resumeChatApi, handleUnauthorized } from '@/api/ai'

const WELCOME_TEXT =
  '您好，我是实验室助手。你可以向我提问怎么预约、取消。也可以说（帮我预约明天下午的科学实验室），确认后我会帮你提交'

function welcomeMessage() {
  return { role: 'assistant', content: WELCOME_TEXT }
}

export function useAgentChat() {
  const user = getUserInfo()
  const cached = loadMessages(user, [])
  const messages = ref(cached.length ? cached : [welcomeMessage()])
  const threadId = ref(loadThreadId(user))
  const chat = reactive(createChatState())
  const input = ref('')
  const loading = ref(false)
  let controller = null

  // 只存 role/content；卡、status、steps 不进缓存
  watch(
    () => messages.value.map(({ role, content }) => ({ role, content })),
    () => saveMessages(user, messages.value),
    { deep: true },
  )

  function toolLabel(evt) {
    return evt.label || evt.name || '工具'
  }

  function markReviewing(assistant) {
    if (!chat.card) return
    assistant.phase = 'reviewing'
    assistant.phaseLabel = '待确认'
  }

  function handleError(evt, assistant) {
    const code = evt.error_code || 'AGENT_RUNTIME_ERROR'
    const text = agentErrorText(code, evt.message)

    assistant.status = ''

    if (code === 'PENDING_INTERRUPT') {
      if (!assistant.content) assistant.content = text
      markReviewing(assistant)
      ElMessage.warning(text)
      return
    }

    if (code === 'THREAD_BUSY') {
      Object.assign(chat, reduce(chat, { type: 'resume_failed', code }))
      if (!assistant.content) assistant.content = text
      markReviewing(assistant)
      ElMessage.warning(text)
      return
    }

    if (code === 'DECISION_NOT_ALLOWED') {
      Object.assign(chat, reduce(chat, { type: 'resume_failed', code }))
      if (!assistant.content) assistant.content = text
      markReviewing(assistant)
      ElMessage.warning(text)
      return
    }

    if (code === 'CHECKPOINTER_UNAVAILABLE') {
      Object.assign(chat, reduce(chat, { type: 'resume_failed', code }))
      if (!assistant.content) assistant.content = text
      markReviewing(assistant)
      ElMessage.warning(text)
      return
    }

    if (code === 'NO_PENDING_INTERRUPT') {
      Object.assign(chat, reduce(chat, { type: 'stale' }))
      if (!assistant.content) assistant.content = text
      ElMessage.info(text)
      return
    }

    if (code === 'INTERRUPT_EXPIRED') {
      Object.assign(chat, reduce(chat, { type: 'expired' }))
      if (!assistant.content) assistant.content = text
      ElMessage.warning(text)
      return
    }

    if (code === 'INVALID_THREAD_ID') {
      threadId.value = null
      clearChatSession(user)
      Object.assign(chat, reduce(chat, { type: 'stale' }))
      if (!assistant.content) assistant.content = text
      ElMessage.warning(text)
      return
    }

    Object.assign(
      chat,
      reduce(chat, chat.card ? { type: 'resume_failed', code } : { type: 'error', code }),
    )
    if (!assistant.content) assistant.content = text
    markReviewing(assistant)
    ElMessage.error(text)
  }

  function handleTransportError(err, assistant) {
    if (err?.code === 401) {
      handleUnauthorized()
      return
    }

    const code = err?.code || 'NETWORK_ERROR'
    let text
    if (err?.code) {
      text = agentErrorText(code, err?.message)
    } else if (err?.name === 'TypeError') {
      text = '网络异常，请刷新页面核对结果'
    } else {
      text = err?.message || '连接中断，请刷新页面核对结果'
    }

    Object.assign(
      chat,
      reduce(chat, chat.card ? { type: 'resume_failed', code } : { type: 'error', code }),
    )

    assistant.status = ''
    if (!assistant.content) assistant.content = text
    markReviewing(assistant)
    ElMessage.error(text)
  }

  function applyEvent(evt, assistant) {
    switch (evt.type) {
      case 'status':
        assistant.status = evt.message || ''
        break

      case 'phase':
        // 已进入待确认，不再让后续 phase 覆盖 reviewing
        if (chat.phase === ChatPhase.AWAITING) break
        if (evt.phase && evt.phase !== assistant.phase) {
          assistant.phase = evt.phase
          assistant.phaseLabel = evt.label || ''
        }
        break

      case 'todo_update':
        if (Array.isArray(evt.todos)) assistant.todos = evt.todos
        break

      case 'tool_start':
        if (evt.name === 'write_todos') break
        assistant.status = `正在${toolLabel(evt)}…`
        assistant.steps.push(`开始：${toolLabel(evt)}`)
        break

      case 'tool_end':
        if (evt.name === 'write_todos') break
        assistant.status = `${toolLabel(evt)}完成`
        assistant.steps.push(`完成：${toolLabel(evt)}`)
        if (evt.preview) assistant.steps.push(`输出结果${evt.preview}`)
        break

      case 'token':
        assistant.content += evt.content || ''
        assistant.status = ''
        break

      case 'interrupt':
        Object.assign(chat, reduce(chat, evt))
        assistant.status = '等待确认'
        assistant.phase = 'reviewing'
        assistant.phaseLabel = '待确认'
        assistant.processOpen = true
        break

      case 'done':
        if (evt.thread_id) {
          threadId.value = evt.thread_id
          saveThreadId(user, evt.thread_id)
        }
        Object.assign(chat, reduce(chat, evt))
        assistant.status = ''
        if (evt.interrupted === true) {
          // 不落 result，避免「库没写却显示已完成」
          assistant.phase = 'reviewing'
          assistant.phaseLabel = '待确认'
        } else {
          assistant.phase = 'result'
          assistant.phaseLabel = '已完成'
          assistant.processOpen = false
        }
        break

      case 'error':
        handleError(evt, assistant)
        break
    }
  }

  async function send(text) {
    const content = (text || '').trim()
    if (!content || isInputLocked(chat.phase, loading.value)) return

    messages.value.push({ role: 'user', content })
    input.value = ''

    const assistant = reactive({
      role: 'assistant',
      content: '',
      status: '正在思考…',
      steps: [],
      phase: 'thinking',
      phaseLabel: '思考中',
      todos: [],
      processOpen: true,
    })
    messages.value.push(assistant)
    loading.value = true
    Object.assign(chat, reduce(chat, { type: 'send' }))

    // 排除刚插入的空 assistant；空 content 不送给后端（ChatMessage min_length=1）
    // 后端 messages 最多 40 条，超长时丢最早的，保留最近 40 条
    const history = messages.value
      .slice(0, -1)
      .filter((item) => item.content && item.content.trim())
      .map(({ role, content: c }) => ({ role, content: c }))
      .slice(-40)

    controller?.abort()
    controller = new AbortController()

    try {
      await chatStreamApi(
        { messages: history, threadId: threadId.value },
        (evt) => applyEvent(evt, assistant),
        controller.signal,
      )
    } catch (err) {
      if (err?.name !== 'AbortError') handleTransportError(err, assistant)
    } finally {
      loading.value = false
      // 正常路径 done 已迁走；只有中止/异常仍停在 streaming 时兜底
      if (chat.phase === ChatPhase.STREAMING) {
        Object.assign(chat, reduce(chat, { type: 'done', interrupted: false }))
      }
      assistant.status = ''
    }
  }

  async function resume(decision) {
    if (!decision || !threadId.value || loading.value || !chat.card) return
    if (decision.type === 'approve' && !canApprove(chat.card)) return
    if (decision.type === 'reject' && !canReject(chat.card)) return

    const assistant = reactive({
      role: 'assistant',
      content: '',
      status: decision.type === 'approve' ? '正在提交…' : '正在处理…',
      steps: [],
      phase: 'executing',
      phaseLabel: '执行中',
      todos: [],
      processOpen: true,
    })
    messages.value.push(assistant)

    loading.value = true
    Object.assign(chat, reduce(chat, { type: 'resume_start' }))

    controller?.abort()
    controller = new AbortController()

    try {
      await resumeChatApi(
        threadId.value,
        decision,
        (evt) => applyEvent(evt, assistant),
        controller.signal,
      )
    } catch (err) {
      if (err?.name !== 'AbortError') handleTransportError(err, assistant)
    } finally {
      loading.value = false

      // 正常路径 done 已迁走；只有 abort/异常仍停在 resuming 时兜底
      if (chat.phase === ChatPhase.RESUMING) {
        Object.assign(
          chat,
          reduce(chat, {
            type: 'done',
            interrupted: !!chat.card,
          }),
        )
      }

      assistant.status = ''

      // 拒绝成功且后端没有正文时补一句，避免空气泡
      if (
        decision.type === 'reject' &&
        chat.phase === ChatPhase.IDLE &&
        !assistant.content.trim()
      ) {
        assistant.content = '已取消本次操作，未提交'
      }
    }
  }

  function approve() {
    return resume(buildResumeDecision('approve'))
  }

  function reject(message) {
    const decision = buildResumeDecision('reject', message)
    if (!decision) {
      ElMessage.warning(`附言最多 ${RESUME_MESSAGE_MAX} 字`)
      return Promise.resolve()
    }
    return resume(decision)
  }

  // L3.4 填充：GET /state → stateFromResponse → Object.assign(chat, next)
  function syncState() {
    return Promise.resolve()
  }

  const abortCurrent = () => {
    controller?.abort()
    controller = null
  }

  onScopeDispose(abortCurrent)

  return {
    messages,
    threadId,
    chat,
    loading,
    input,
    send,
    approve,
    reject,
    syncState,
  }
}
