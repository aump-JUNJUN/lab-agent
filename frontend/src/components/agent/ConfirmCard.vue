<template>
  <div class="confirm-card" :class="{ 'confirm-card--expired': card.expired }">
    <div class="confirm-card__head">
      <el-icon><WarningFilled /></el-icon>
      <span>{{ title }}</span>
    </div>

    <div v-if="card.expired" class="confirm-card__expired">确认已过期，请重新发起</div>

    <template v-else>
      <pre class="confirm-card__summary">{{ card.summary || '请核对本次操作' }}</pre>

      <div v-if="missingFieldsText" class="confirm-card__missing">
        还需要补充：{{ missingFieldsText }}
      </div>

      <div class="confirm-card__actions">
        <el-button
          v-if="canApprove"
          type="primary"
          :loading="actionsEnabled && busy"
          :disabled="!actionsEnabled || disabled || busy || rejectOpen"
          @click="requestApprove"
        >
          {{ approveText }}
        </el-button>
        <el-button
          :loading="actionsEnabled && busy && !canApprove"
          :disabled="!actionsEnabled || disabled || busy || rejectOpen"
          @click="requestReject"
        >
          拒绝并重新描述
        </el-button>
      </div>

      <div v-if="rejectOpen" class="confirm-card__reject">
        <el-input
          v-model="rejectText"
          type="textarea"
          :rows="2"
          :maxlength="RESUME_MESSAGE_MAX"
          show-word-limit
          :disabled="busy"
          placeholder="本次不会提交，请说明要改什么（可留空）"
        />
        <div class="confirm-card__reject-actions">
          <el-button :disabled="busy" @click="resetReject">取消</el-button>
          <el-button type="danger" :disabled="busy || rejectTooLong" @click="submitReject">
            提交
          </el-button>
        </div>
      </div>

      <div v-if="hint" class="confirm-card__hint">{{ hint }}</div>
      <div class="confirm-card__expiry">{{ expiryText }}</div>
    </template>
  </div>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { WarningFilled } from '@element-plus/icons-vue'
import { RESUME_MESSAGE_MAX } from '@/utils/chatState'

const props = defineProps({
  card: { type: Object, required: true },
  busy: { type: Boolean, default: false },
  // L3.2 固定 false；L3.3 打开后才真正 emit
  actionsEnabled: { type: Boolean, default: false },
  disabled: { type: Boolean, default: false },
  hint: { type: String, default: '确认功能即将接通，当前不会提交' },
})
const emit = defineEmits(['approve', 'reject'])

// interrupt_type 与后端 WRITE_TOOLS 名称一致（check_in / check_out）
const TITLES = {
  reservation_create: '待确认预约',
  reservation_cancel: '待确认取消',
  reservation_check_in: '待确认签到',
  reservation_check_out: '待确认签退',
  multiple: '一次只能确认一个操作',
  unknown: '待确认操作',
}

const APPROVE_TEXTS = {
  reservation_create: '确认提交',
  reservation_cancel: '确认取消',
  reservation_check_in: '确认签到',
  reservation_check_out: '确认签退',
}

const title = computed(() => TITLES[props.card.interruptType] || '待确认操作')
const approveText = computed(() => APPROVE_TEXTS[props.card.interruptType] || '确认')

const canApprove = computed(
  () =>
    props.card.expired !== true &&
    Array.isArray(props.card.allowedDecisions) &&
    props.card.allowedDecisions.includes('approve'),
)

const missingFieldsText = computed(() => {
  const fields = Array.isArray(props.card.missingFields) ? props.card.missingFields : []
  return fields.join('、')
})

const expiryText = computed(() => {
  if (!props.card.expiresAt) return '确认 15 分钟内有效'
  const date = new Date(props.card.expiresAt)
  if (Number.isNaN(date.getTime())) return '确认 15 分钟内有效'
  return `确认有效至 ${date.toLocaleTimeString('zh-CN', {
    hour: '2-digit',
    minute: '2-digit',
  })}`
})

const rejectOpen = ref(false)
const rejectText = ref('')

const rejectTooLong = computed(() => rejectText.value.length > RESUME_MESSAGE_MAX)

function requestApprove() {
  if (!props.actionsEnabled || props.disabled || props.busy) return
  if (!canApprove.value) return
  emit('approve')
}

function requestReject() {
  if (!props.actionsEnabled || props.disabled || props.busy || rejectOpen.value) return
  rejectOpen.value = true
}

function resetReject() {
  rejectOpen.value = false
  rejectText.value = ''
}

function submitReject() {
  if (!props.actionsEnabled || props.disabled || props.busy) return
  if (rejectTooLong.value) return
  emit('reject', rejectText.value.trim())
  resetReject()
}

watch(() => props.card, resetReject)
watch(
  () => props.actionsEnabled,
  (enabled) => {
    if (!enabled) resetReject()
  },
)
watch(
  () => props.disabled,
  (disabled) => {
    if (disabled) resetReject()
  },
)
watch(
  () => props.busy,
  (busy) => {
    if (busy) resetReject()
  },
)
</script>

<style scoped>
.confirm-card {
  margin: 8px 0 12px;
  padding: 12px 14px;
  border: 1px solid #b3d8ff;
  border-radius: 8px;
  background: #f2f8ff;
}
.confirm-card--expired {
  border-color: #dcdfe6;
  background: #f5f7fa;
  color: #909399;
}
.confirm-card__head {
  display: flex;
  align-items: center;
  gap: 6px;
  font-weight: 600;
  color: #303133;
}
.confirm-card__expired {
  margin-top: 8px;
  font-size: 13px;
}
.confirm-card__summary {
  margin: 8px 0;
  max-height: 220px;
  overflow: auto;
  white-space: pre-wrap;
  word-break: break-word;
  font: inherit;
  color: #303133;
}
.confirm-card__missing {
  margin: 6px 0;
  font-size: 12px;
  color: #e6a23c;
}
.confirm-card__actions {
  display: flex;
  gap: 8px;
  margin-top: 10px;
}
.confirm-card__reject {
  margin-top: 10px;
}
.confirm-card__reject-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 8px;
}
.confirm-card__hint {
  margin-top: 8px;
  font-size: 12px;
  color: #909399;
}
.confirm-card__expiry {
  margin-top: 8px;
  font-size: 12px;
  color: #909399;
}
</style>
