<template>
  <div>
    <el-card>
      <template #header>
        <div style="font-size: 16px; font-weight: bold">
          <span>AI智能助手</span>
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

      <!-- L3.3：可操作确认卡；卡不是消息，不参与 messages 缓存 -->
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
      <div v-else-if="chat.phase === 'awaiting'" class="chat-notice">
        确认信息暂时不可用，请刷新页面重试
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
      <div v-if="inputLocked" class="chat-hint">请先处理上方确认</div>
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
import { ChatPhase, isInputLocked } from '@/utils/chatState'

const { messages, threadId, chat, loading, input, send, approve, reject } = useAgentChat()

const listRef = ref()
const inputLocked = computed(() => isInputLocked(chat.phase, loading.value))
const inputPlaceholder = computed(() =>
  inputLocked.value ? '请先处理上方确认' : '问问实验室怎么预约、开放时间...',
)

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
.chat-notice {
  margin: 8px 0;
  padding: 10px 12px;
  border-radius: 6px;
  background: #fdf6ec;
  color: #e6a23c;
  font-size: 13px;
}
</style>
