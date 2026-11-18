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
            marginBottom: '12px'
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
              boxShadow: '0 1px 2px rgba(0, 0, 0, 0.06)'
            }"
          >
            <div v-if="showProcess(item)" style="margin-bottom: 8px">
              <button
                type="button"
                style="border: none; background: transparent; padding: 0; color: #909399; font-size: 12px; cursor: pointer"
                @click="item.processOpen = !item.processOpen"
              >{{ item.processOpen ? '过程 ▾' : '过程 ▸' }}</button>
              <div v-show="item.processOpen" style="margin-top: 6px">
                <div v-if="item.status" style="margin-bottom: 6px; font-size: 12px; color: #909399">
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
      <!-- 输入框 -->
      <div style="margin-top: 12px; display: flex; gap: 8px; align-items: flex-end">
        <el-input
          v-model="input"
          type="textarea"
          :rows="2"
          placeholder="问问实验室怎么预约、开放时间..."
          @keydown.enter.exact.prevent="handleSend"
          @keydown.enter.shift.stop
        ></el-input>
        <el-button type="primary" @click="handleSend" :loading="loading">发送</el-button>
      </div>
    </el-card>
  </div>
</template>

<script setup>
import { chatStreamApi } from '@/api/ai'
import { agentErrorText } from '@/constants/agentErrors'
import PhaseBar from '@/components/agent/PhaseBar.vue'
import TodoListPanel from '@/components/agent/TodoListPanel.vue'
import { ref, reactive, nextTick, watch, onMounted } from 'vue'
import { getUserInfo } from '@/utils/auth'
import { ElMessage } from 'element-plus'
import { marked } from 'marked'
import DOMPurify from 'dompurify' // 过滤危险的 HTML，防止 XSS 攻击

// AI_CHAT_SESSION_CACHE_V1
const chatUser = getUserInfo()
const chatCacheKey = chatUser?.id != null
  ? `ai-chat-messages:v1:${chatUser.role || 'user'}:${chatUser.id}`
  : null

const readChatMessages = (fallback) => {
  if (!chatCacheKey) return fallback
  try {
    const cached = JSON.parse(sessionStorage.getItem(chatCacheKey))
    if (
      Array.isArray(cached) &&
      cached.length > 0 &&
      cached.every(item =>
        item &&
        ['user', 'assistant'].includes(item.role) &&
        typeof item.content === 'string'
      )
    ) {
      return cached.map(({ role, content }) => ({ role, content }))
    }
  } catch {
    // 缓存不可用时正常显示初始消息
  }
  return fallback
}

const messages = ref(readChatMessages([
  {
    role: 'assistant',
    content:
      '您好，我是实验室助手。你可以向我提问怎么预约、取消。也可以说（帮我预约明天下午的科学实验室），确认后我会帮你提交'
  }
]))
const input = ref('')
const loading = ref(false)
const listRef = ref()

const scrollToBottom = () => {
  nextTick(() => {
    const elem = listRef.value
    if (elem) elem.scrollTop = elem.scrollHeight
  })
}

watch(
  () => messages.value.map(({ role, content }) => ({ role, content })),
  history => {
    if (!chatCacheKey) return
    try {
      sessionStorage.setItem(
        chatCacheKey,
        JSON.stringify(history.filter(item => item.content.trim()))
      )
    } catch {
      // 存储不可用或空间不足时，不影响对话
    }
  },
  { deep: true }
)

onMounted(scrollToBottom)

const showProcess = (item) =>
  item.role === 'assistant' && (item.phase || item.steps?.length || item.todos?.length)

const pushStep = (assistant, evt) => {
  if (evt.name === 'write_todos') return
  const label = evt.label || evt.name || '工具'
  if (evt.type === 'tool_start') {
    assistant.status = `正在${label}…`
    assistant.steps.push(`开始：${label}`)
  } else if (evt.type === 'tool_end') {
    assistant.status = `${label}完成`
    assistant.steps.push(`完成：${label}`)
    if (evt.preview) assistant.steps.push(`输出结果${evt.preview}`)
  }
}

const handleSend = async () => {
  const text = input.value.trim()
  if (!text || loading.value) return

  messages.value.push({ role: 'user', content: text })
  input.value = ''
  loading.value = true
  scrollToBottom()

  // 必须用 reactive：普通对象 push 后再改字段，视图可能不更新
  const assistant = reactive({
    role: 'assistant',
    content: '',
    status: '正在思考…',
    steps: [],
    phase: 'thinking',
    phaseLabel: '思考中',
    todos: [],
    processOpen: true
  })
  messages.value.push(assistant)

  const history = messages.value
    .filter((item) => item.role === 'user' || item.role === 'assistant')
    .slice(0, -1) // 去掉刚插入的空助手，避免把空 content 送回去
    // 只保留 role/content；status、steps 丢掉
    .map(({ role, content }) => ({ role, content }))

  try {
    // 第二个参数是回调：每解析出一条 SSE 事件就进一次
    await chatStreamApi({ messages: history }, (evt) => {
      if (evt.type === 'status') {
        assistant.status = evt.message || '正在思考…'
      } else if (evt.type === 'phase') {
        if (evt.phase && evt.phase !== assistant.phase) {
          assistant.phase = evt.phase
          assistant.phaseLabel = evt.label || ''
        }
      } else if (evt.type === 'todo_update') {
        if (Array.isArray(evt.todos) && evt.todos.length) {
          assistant.todos = evt.todos
        }
      } else if (evt.type === 'tool_start' || evt.type === 'tool_end') {
        pushStep(assistant, evt)
      } else if (evt.type === 'token') {
        assistant.content += evt.content || ''
        assistant.status = ''
      } else if (evt.type === 'done') {
        assistant.status = ''
        if (!assistant.phase || assistant.phase === 'thinking') {
          assistant.phase = 'result'
          assistant.phaseLabel = '已完成'
        }
        assistant.processOpen = false
      } else if (evt.type === 'error') {
        assistant.status = ''
        assistant.processOpen = true
        const text = agentErrorText(evt.error_code, evt.message)
        if (!assistant.content) {
          assistant.content = text
        }
        ElMessage.error(text)
      }
      scrollToBottom()
    })
  } catch (err) {
    assistant.status = ''
    if (!assistant.content) {
      assistant.content = err.message || '网络异常'
    }
    ElMessage.error(err.message || '网络异常')
  } finally {
    loading.value = false
    assistant.status = ''
    scrollToBottom()
  }
}

// 将 markdown 字符串转换为安全的 HTML 字符串
const parseMarkdown = (text) => {
  if (!text) return ''
  marked.setOptions({ breaks: true }) // 把 \n 转换成 <br>
  // 使用 marked 解析，然后用 DOMPurify 清理
  const rawHtml = marked.parse(text)
  return DOMPurify.sanitize(rawHtml)
}
</script>
