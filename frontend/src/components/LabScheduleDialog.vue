<template>
  <el-dialog
    :model-value="visible"
    :title="`${lab?.name || '实验室'} · 作息配置`"
    width="680"
    @open="load"
    @close="emit('update:visible', false)"
  >
    <el-alert
      title="默认周一至周六 08:00-17:00，周日不开放；保存后只影响后续预约校验，不影响已有申请"
      type="info"
      :closable="false"
      style="margin-bottom: 12px"
    />

    <el-table :data="rows" v-loading="loading" style="width: 100%">
      <el-table-column label="星期" width="90">
        <template #default="{ row }">{{ weekdayText(row.weekday) }}</template>
      </el-table-column>
      <el-table-column label="开放" width="90">
        <template #default="{ row }">
          <el-switch
            v-model="row.is_open"
            :active-value="1"
            :inactive-value="0"
            @change="handleToggle(row)"
          />
        </template>
      </el-table-column>
      <el-table-column label="开始时间">
        <template #default="{ row }">
          <el-time-picker
            v-model="row.open_time"
            :disabled="row.is_open === 0"
            format="HH:mm"
            value-format="HH:mm"
            placeholder="开始时间"
            style="width: 100%"
          />
        </template>
      </el-table-column>
      <el-table-column label="结束时间">
        <template #default="{ row }">
          <el-time-picker
            v-model="row.close_time"
            :disabled="row.is_open === 0"
            format="HH:mm"
            value-format="HH:mm"
            placeholder="结束时间"
            style="width: 100%"
          />
        </template>
      </el-table-column>
    </el-table>

    <template #footer>
      <el-button @click="emit('update:visible', false)">取消</el-button>
      <el-button type="primary" :loading="saving" @click="handleSave">保存</el-button>
    </template>
  </el-dialog>
</template>

<script setup>
import { getLabSchedule, saveLabSchedule } from '@/api/lab'
import { weekdayText } from '@/utils/constants'
import { ElMessage } from 'element-plus'
import { ref } from 'vue'

const props = defineProps({
  visible: Boolean,
  lab: { type: Object, default: null }
})

const emit = defineEmits(['update:visible', 'saved'])

const rows = ref([])
const loading = ref(false)
const saving = ref(false)

const load = async () => {
  if (!props.lab?.id) return
  loading.value = true
  try {
    const res = await getLabSchedule(props.lab.id)
    if (res.code === 200) {
      rows.value = res.data.map((r) => ({ ...r }))
    }
  } finally {
    loading.value = false
  }
}

const handleToggle = (row) => {
  if (row.is_open === 0) {
    row.open_time = null
    row.close_time = null
    return
  }
  if (!row.open_time) row.open_time = '08:00'
  if (!row.close_time) row.close_time = '17:00'
}

const validate = () => {
  for (const row of rows.value) {
    if (row.is_open !== 1) continue
    if (!row.open_time || !row.close_time) {
      ElMessage.warning(`${weekdayText(row.weekday)}必须填写开始和结束时间`)
      return false
    }
    if (row.open_time >= row.close_time) {
      ElMessage.warning(`${weekdayText(row.weekday)}的开始时间必须早于结束时间`)
      return false
    }
  }
  return true
}

const handleSave = async () => {
  if (!validate()) return
  saving.value = true
  try {
    const res = await saveLabSchedule(props.lab.id, {
      schedules: rows.value.map(({ weekday, is_open, open_time, close_time }) => ({
        weekday,
        is_open,
        open_time,
        close_time
      }))
    })
    if (res.code === 200) {
      ElMessage.success('作息保存成功')
      emit('saved')
      emit('update:visible', false)
    }
  } finally {
    saving.value = false
  }
}
</script>
