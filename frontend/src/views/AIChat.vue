<template>
  <div>
    <el-card>
      <template #header>
        <div
          style="
            display: flex;
            align-items: center;
            justify-content: space-between;
            font-size: 16px;
            font-weight: bold;
          "
        >
          <span>AI智能助手</span>
          <el-button
            size="small"
            :disabled="newChatDisabled"
            :title="newChatDisabled ? '请等待当前请求结束' : '开始新会话'"
            @click="newChat"
          >
            新会话
          </el-button>
        </div>
      </template>

      <div
        ref="listRef"
        class="chat-list"
        style="
          height: 480px;
          overflow-y: auto;
          padding: 8px 4px;
          background-color: #fafafa;
          border-radius: 6px;
        "
      >
        <div
          v-for="(item, index) in messages"
          :key="index"
          :style="{
            display: 'flex',
            justifyContent: item.role === 'user' ? 'flex-end' : 'flex-start',
            marginBottom: '12px',
          }"
        >
          <div
            :style="{
              maxWidth: '70%',
              padding: '10px 12px',
              borderRadius: '8px',
              backgroundColor: item.role === 'user' ? '#409eff' : '#fff',
              color: item.role === 'user' ? '#fff' : '#333',
              lineHeight: '1.6',
              boxShadow: '0 1px 2px rgba(0, 0, 0, 0.06)',
            }"
          >
            <div v-if="showProcess(item)" style="margin-bottom: 8px">
              <button
                type="button"
                style="
                  border: none;
                  background: transparent;
                  padding: 0;
                  color: #909399;
                  font-size: 12px;
                  cursor: pointer;
                "
                @click="item.processOpen = !item.processOpen"
              >
                {{ item.processOpen ? '过程 ▾' : '过程 ▸' }}
              </button>
              <div v-show="item.processOpen" style="margin-top: 6px">
                <div
                  v-if="item.status"
                  style="margin-bottom: 6px; font-size: 12px; color: #909399"
                >
                  {{ item.status }}
                </div>
                <PhaseBar v-if="item.phase" :phase="item.phase" />
                <TodoListPanel :todos="item.todos || []" />
                <div
                  v-if="item.steps?.length"
                  style="margin-top: 6px; font-size: 12px; color: #909399; line-height: 1.5"
                >
                  <div v-for="(step, i) in item.steps" :key="i">· {{ step }}</div>
                </div>
              </div>
            </div>
            <div v-html="parseMarkdown(item.content)"></div>
          </div>
        </div>
      </div>

      <!-- L3.4：有卡先画卡；/state 中画骨架；降级态可重连 -->
      <ConfirmCard
        v-if="chat.card"
        :card="chat.card"
        :busy="cardBusy"
        :disabled="cardDisabled"
        :actions-enabled="true"
        :hint="cardHint"
        @approve="approve"
        @reject="reject"
      />
      <el-skeleton
        v-else-if="syncing"
        class="chat-state-skeleton"
        :rows="3"
        animated
      />
      <div v-else-if="stateNotice" class="chat-notice">
        <span>{{ stateNotice.text }}</span>
        <el-button
          v-if="stateNotice.retry && threadId"
          size="small"
          :loading="syncing"
          :disabled="syncing"
          @click="syncState()"
        >
          重新连接
        </el-button>
      </div>

      <div class="chat-input">
        <el-input
          v-model="input"
          type="textarea"
          :rows="2"
          :disabled="inputLocked"
          :placeholder="inputPlaceholder"
          @keydown.enter.exact.prevent="handleSend"
          @keydown.enter.shift.stop
        />
        <el-button
          type="primary"
          :loading="loading"
          :disabled="inputLocked"
          @click="handleSend"
        >
          发送
        </el-button>
      </div>
      <div v-if="inputHint" class="chat-hint">{{ inputHint }}</div>
    </el-card>
  </div>
</template>

<script setup>
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { marked } from 'marked'
import DOMPurify from 'dompurify'
import ConfirmCard from '@/components/agent/ConfirmCard.vue'
import PhaseBar from '@/components/agent/PhaseBar.vue'
import TodoListPanel from '@/components/agent/TodoListPanel.vue'
import { useAgentChat } from '@/composables/useAgentChat'
import { agentErrorText } from '@/constants/agentErrors'
import { ChatPhase, isInputLocked } from '@/utils/chatState'

const {
  messages,
  threadId,
  chat,
  loading,
  syncing,
  input,
  send,
  approve,
  reject,
  syncState,
  newChat,
} = useAgentChat()

const listRef = ref()
const inputLocked = computed(() => isInputLocked(chat.phase, loading.value))
const newChatDisabled = computed(() => loading.value)

// 仅「再拉 /state 有意义」的错误码才展示「重新连接」
const STATE_RETRY_CODES = new Set(['STATE_UNAVAILABLE', 'CHECKPOINTER_UNAVAILABLE'])

// AGENT_DISABLED / CLIENT_UPGRADE_REQUIRED 共用 DISABLED，靠 errorCode 区分文案
const disabledText = computed(() =>
  agentErrorText(chat.errorCode || 'AGENT_DISABLED'),
)

/** 状态说明只出在 hint；锁定期 placeholder 为空，避免双行。AWAITING 优先于 loading。 */
const lockCopy = computed(() => {
  const phase = chat.phase
  if (phase === ChatPhase.DISABLED) {
    return { hint: disabledText.value, placeholder: '' }
  }
  if (phase === ChatPhase.RESUMING) {
    return { hint: '正在提交确认…', placeholder: '' }
  }
  if (phase === ChatPhase.AWAITING) {
    return chat.card
      ? { hint: '请先处理上方确认', placeholder: '' }
      : { hint: '', placeholder: '' }
  }
  if (phase === ChatPhase.STREAMING || loading.value) {
    return { hint: '请等待回复', placeholder: '' }
  }
  return { hint: '', placeholder: '问问实验室怎么预约、开放时间...' }
})

const inputHint = computed(() => lockCopy.value.hint)
const inputPlaceholder = computed(() => lockCopy.value.placeholder)

const stateNotice = computed(() => {
  if (chat.phase === ChatPhase.EXPIRED) {
    return { text: '上次确认已过期，请重新描述需求', retry: false }
  }
  if (chat.phase === ChatPhase.READONLY) {
    return {
      text: agentErrorText('WRITE_CHANNEL_NOT_READY'),
      retry: false,
    }
  }
  if (chat.phase === ChatPhase.DISABLED) {
    return { text: disabledText.value, retry: false }
  }
  if (chat.phase === ChatPhase.ERROR) {
    const code = chat.errorCode || 'STATE_UNAVAILABLE'
    return {
      text: agentErrorText(code),
      retry: STATE_RETRY_CODES.has(code) && !!threadId.value,
    }
  }
  if (chat.errorCode === 'INVALID_THREAD_ID') {
    return {
      text: agentErrorText('INVALID_THREAD_ID'),
      retry: false,
    }
  }
  if (chat.phase === ChatPhase.AWAITING && !chat.card) {
    return {
      text: '确认信息暂时不可用，请重新连接',
      retry: !!threadId.value,
    }
  }
  return null
})

// interrupt 到达时 loading 仍 true，但不显示「正在提交」；只在 resuming / card.busy 时 busy
const cardBusy = computed(
  () =>
    (loading.value && chat.phase === ChatPhase.RESUMING) || chat.card?.busy === true,
)
const cardDisabled = computed(
  () => !threadId.value || loading.value || chat.phase !== ChatPhase.AWAITING,
)
const cardHint = computed(() => {
  if (loading.value && chat.phase === ChatPhase.AWAITING) {
    return '正在准备确认…'
  }
  if (!threadId.value) {
    return '会话标识缺失，请刷新页面恢复'
  }
  return ''
})

const handleSend = () => send(input.value)

const scrollToBottom = () => {
  nextTick(() => {
    const elem = listRef.value
    if (elem) elem.scrollTop = elem.scrollHeight
  })
}

onMounted(scrollToBottom)

watch(
  () => messages.value.map(({ role, content }) => ({ role, content })),
  () => scrollToBottom(),
  { deep: true },
)

const showProcess = (item) =>
  item.role === 'assistant' && (item.phase || item.steps?.length || item.todos?.length)

const parseMarkdown = (text) => {
  if (!text) return ''
  marked.setOptions({ breaks: true })
  return DOMPurify.sanitize(marked.parse(text))
}
</script>

<style scoped>
.chat-input {
  margin-top: 12px;
  display: flex;
  gap: 8px;
  align-items: flex-end;
}
.chat-hint {
  margin-top: 6px;
  font-size: 12px;
  color: #909399;
}
.chat-state-skeleton {
  margin: 8px 0 12px;
}
.chat-notice {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin: 8px 0 12px;
  padding: 10px 12px;
  border: 1px solid #e4e7ed;
  border-radius: 6px;
  background: #f5f7fa;
  color: #606266;
  font-size: 13px;
}
</style>
