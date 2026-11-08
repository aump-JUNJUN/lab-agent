<template>
  <el-dialog
    :model-value="visible"
    title="提交使用申请"
    width="760"
    @open="handleOpen"
    @close="emit('update:visible', false)"
  >
    <el-form ref="formRef" :rules="rules" :model="form" label-width="90px">
      <el-form-item label="实验室">
        <el-input :model-value="lab?.name" disabled />
        <el-tag
          size="small"
          :type="LAB_TYPE_TAG_TYPE[lab?.type] || 'info'"
          style="margin-left: 8px"
        >
          {{ labTypeText(lab?.type) }}
        </el-tag>
      </el-form-item>

      <el-alert
        v-if="lab?.type === 'exclusive'"
        title="独占实验室：提交后整间归你使用，同一时段他人无法预约"
        type="warning"
        :closable="false"
        style="margin-bottom: 12px"
      />
      <el-alert
        v-if="openStatus && !openStatus.is_open"
        :title="openStatus.message || '当天不开放'"
        type="error"
        :closable="false"
        show-icon
        style="margin-bottom: 12px"
      />
      <el-alert
        v-else-if="openStatus?.is_open"
        :title="`当天开放：${openStatus.open_time} - ${openStatus.close_time}`"
        type="success"
        :closable="false"
        show-icon
        style="margin-bottom: 12px"
      />
      <el-alert
        v-if="availability && !availability.available && (!openStatus || openStatus.is_open)"
        :title="labBlockedText"
        type="error"
        :closable="false"
        show-icon
        style="margin-bottom: 12px"
      />

      <el-form-item label="用途" prop="purpose">
        <el-select v-model="form.purpose" placeholder="请选择用途" style="width: 100%">
          <el-option
            v-for="opt in PURPOSE_OPTIONS"
            :key="opt.value"
            :value="opt.value"
            :label="opt.label"
          />
        </el-select>
      </el-form-item>

      <el-form-item label="人数" prop="people_count">
        <el-input-number v-model="form.people_count" :min="1" :max="peopleMax" />
        <span v-if="lab" style="margin-left: 8px; color: #999; font-size: 12px">
          实验室容量 {{ lab.capacity }} 人
        </span>
        <span v-if="availability" style="margin-left: 8px; color: #999; font-size: 12px">
          该时段剩余 {{ availability.remaining_seats }} 个座位
        </span>
      </el-form-item>

      <el-form-item label="课程/课题" prop="course">
        <el-input
          v-model="form.course"
          :placeholder="courseRequired ? '请输入课程或课题' : '个人练习可不填'"
          maxlength="100"
        />
      </el-form-item>

      <el-form-item label="预约日期" prop="date">
        <el-date-picker
          v-model="form.date"
          type="date"
          format="YYYY-MM-DD"
          value-format="YYYY-MM-DD"
          placeholder="请选择日期"
          :disabled-date="disabledDate"
          style="width: 100%"
        />
      </el-form-item>

      <el-form-item label="开始时间" prop="startTime">
        <el-time-picker
          v-model="form.startTime"
          format="HH:mm"
          value-format="HH:mm"
          placeholder="请选择开始时间"
          style="width: 100%"
        />
      </el-form-item>

      <el-form-item label="结束时间" prop="endTime">
        <el-time-picker
          v-model="form.endTime"
          format="HH:mm"
          value-format="HH:mm"
          placeholder="请选择结束时间"
          style="width: 100%"
        />
      </el-form-item>

      <el-form-item label="设备">
        <div style="width: 100%">
          <div style="margin-bottom: 6px; color: #999; font-size: 12px">
            设备可选；不勾选则仅预约座位
          </div>
          <el-table
            ref="equipmentTableRef"
            :data="equipmentList"
            row-key="id"
            max-height="240"
            empty-text="该实验室暂无设备"
            v-loading="equipmentLoading || availabilityLoading"
            style="width: 100%"
            @selection-change="handleSelectionChange"
          >
            <el-table-column type="selection" width="48" :selectable="isSelectable" />
            <el-table-column prop="name" label="设备名称" min-width="140">
              <template #default="{ row }">
                <div>{{ row.name }}</div>
                <div style="margin-top: 4px; display: flex; gap: 4px; flex-wrap: wrap">
                  <el-tag v-if="row.require_training" size="small" type="warning">须培训</el-tag>
                  <el-tag
                    v-if="row.availability && row.require_training"
                    size="small"
                    :type="trainingStatusTagType(row.availability.training_status)"
                  >
                    {{ trainingStatusText(row.availability.training_status) }}
                  </el-tag>
                  <el-tooltip
                    v-if="row.availability && !row.availability.available"
                    :content="equipmentReason(row)"
                    placement="top"
                  >
                    <el-tag size="small" type="danger">不可约</el-tag>
                  </el-tooltip>
                </div>
              </template>
            </el-table-column>
            <el-table-column prop="spec" label="型号规格" />
            <el-table-column label="状态" width="80">
              <template #default="{ row }">
                <el-tag size="small" :type="row.status === 1 ? 'success' : 'danger'">
                  {{ row.status === 1 ? '正常' : '维修中' }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="quantity" label="档案数量" width="90" />
            <el-table-column label="本时段剩余" width="100">
              <template #default="{ row }">
                <span v-if="row.availability">{{ row.availability.remaining_quantity }}</span>
                <span v-else>-</span>
              </template>
            </el-table-column>
            <el-table-column label="使用数量" width="130">
              <template #default="{ row }">
                <el-input-number
                  v-model="row.usedQuantity"
                  :min="1"
                  :max="quantityMax(row)"
                  size="small"
                  :disabled="!isSelected(row)"
                />
              </template>
            </el-table-column>
          </el-table>
        </div>
      </el-form-item>

      <el-form-item label="备注">
        <el-input
          type="textarea"
          v-model="form.remark"
          placeholder="请输入备注信息"
          maxlength="255"
        />
      </el-form-item>
    </el-form>

    <template #footer>
      <el-button @click="emit('update:visible', false)">取消</el-button>
      <el-button
        type="primary"
        :loading="submitting || statusLoading || availabilityLoading"
        :disabled="!canSubmit"
        @click="handleSubmit"
      >
        确定
      </el-button>
    </template>
  </el-dialog>
</template>

<script setup>
import { getLabOpenStatus } from '@/api/lab'
import { createReservationApi, getAvailability } from '@/api/reservation'
import { getLabEquipmentList } from '@/api/equipment'
import {
  COURSE_REQUIRED_PURPOSES,
  LAB_TYPE_TAG_TYPE,
  PURPOSE_OPTIONS,
  labTypeText,
  trainingStatusTagType,
  trainingStatusText
} from '@/utils/constants'
import { ElMessage } from 'element-plus'
import { computed, nextTick, reactive, ref, watch } from 'vue'

const props = defineProps({
  visible: Boolean,
  lab: { type: Object, default: null },
  preselectEquipmentId: { type: Number, default: null }
})

const emit = defineEmits(['update:visible'])

const submitting = ref(false)
const formRef = ref()
const equipmentTableRef = ref()
const equipmentList = ref([])
const selectedRows = ref([])
const equipmentLoading = ref(false)

const form = reactive({
  purpose: '',
  people_count: 1,
  course: '',
  date: '',
  startTime: '09:00',
  endTime: '17:00',
  remark: ''
})

const openStatus = ref(null)
const statusLoading = ref(false)
const availability = ref(null)
const availabilityLoading = ref(false)
let availabilityTimer = null
let availabilitySeq = 0

const courseRequired = computed(() => COURSE_REQUIRED_PURPOSES.includes(form.purpose))

// 共享实验室人数不超过容量；独占实验室不设上限
const peopleMax = computed(() => (props.lab?.type === 'shared' ? props.lab.capacity : undefined))

const validateCourse = (rule, value, callback) => {
  if (!courseRequired.value) return callback()
  if (!value || !value.trim()) {
    return callback(new Error('该用途下必须填写课程/课题'))
  }
  callback()
}

const rules = computed(() => ({
  purpose: [{ required: true, message: '请选择用途', trigger: 'change' }],
  people_count: [{ required: true, message: '请输入人数', trigger: 'blur' }],
  date: [{ required: true, message: '请选择预约日期', trigger: 'change' }],
  startTime: [{ required: true, message: '请选择开始时间', trigger: 'change' }],
  endTime: [{ required: true, message: '请选择结束时间', trigger: 'change' }],
  course: [{ validator: validateCourse, trigger: 'blur' }]
}))

watch(
  () => form.purpose,
  () => formRef.value?.clearValidate('course')
)

const isSelectable = (row) => {
  if (row.status !== 1) return false
  if (!row.availability) return true
  return row.availability.available
}
const isSelected = (row) => selectedRows.value.some((r) => r.id === row.id)

const quantityMax = (row) => {
  if (row.availability) return Math.max(1, row.availability.remaining_quantity)
  return row.quantity
}

const equipmentReason = (row) => {
  const reasons = row.availability?.reasons || []
  return reasons.map((item) => item.message).join('；') || '该设备该时段不可约'
}

const labBlockedText = computed(() => {
  const reasons = availability.value?.reasons || []
  return reasons.map((item) => item.message).join('；') || '该时段不可约'
})

const canSubmit = computed(() => {
  if (openStatus.value && !openStatus.value.is_open) return false
  if (availabilityLoading.value) return false
  if (availability.value && !availability.value.available) return false
  return selectedRows.value.every(
    (row) => isSelectable(row) && row.usedQuantity >= 1 && row.usedQuantity <= quantityMax(row)
  )
})

const handleSelectionChange = (rows) => {
  selectedRows.value = rows
}

const disabledDate = (time) => {
  const today = new Date()
  today.setHours(0, 0, 0, 0)
  return time.getTime() < today.getTime()
}

const loadEquipment = async () => {
  if (!props.lab?.id) return
  equipmentLoading.value = true
  try {
    const res = await getLabEquipmentList(props.lab.id)
    if (res.code === 200) {
      equipmentList.value = (res.data?.list || []).map((e) => ({
        ...e,
        usedQuantity: 1
      }))
    }
  } catch {
    equipmentList.value = []
  } finally {
    equipmentLoading.value = false
  }
}

const resetForm = () => {
  Object.assign(form, {
    purpose: '',
    people_count: 1,
    course: '',
    date: '',
    startTime: '09:00',
    endTime: '17:00',
    remark: ''
  })
  openStatus.value = null
  clearTimeout(availabilityTimer)
  availabilitySeq++
  availability.value = null
  availabilityLoading.value = false
  equipmentList.value = []
  selectedRows.value = []
  formRef.value?.clearValidate()
  equipmentTableRef.value?.clearSelection()
}

const handleOpen = async () => {
  resetForm()
  await loadEquipment()

  if (props.preselectEquipmentId) {
    await nextTick()
    const row = equipmentList.value.find((e) => e.id === props.preselectEquipmentId)
    if (row && row.status === 1) {
      equipmentTableRef.value?.toggleRowSelection(row, true)
    }
  }
}

const syncTimeRange = (status) => {
  if (!form.startTime || form.startTime < status.open_time) {
    form.startTime = status.open_time
  }
  if (!form.endTime || form.endTime > status.close_time) {
    form.endTime = status.close_time
  }
}

const loadOpenStatus = async () => {
  openStatus.value = null
  if (!props.lab?.id || !form.date) return
  statusLoading.value = true
  try {
    const res = await getLabOpenStatus(props.lab.id, form.date)
    if (res.code === 200) {
      openStatus.value = res.data
      if (res.data.is_open) syncTimeRange(res.data)
    }
  } finally {
    statusLoading.value = false
  }
}

watch(() => form.date, loadOpenStatus)

const applyAvailability = (labResult) => {
  availability.value = labResult
  const byId = new Map((labResult?.equipments || []).map((item) => [item.equipment_id, item]))
  equipmentList.value.forEach((row) => {
    row.availability = byId.get(row.id) || null
    if (row.availability) {
      const max = Math.max(1, row.availability.remaining_quantity)
      if (row.usedQuantity > max) row.usedQuantity = max
    }
  })
  nextTick(reconcileSelection)
}

const reconcileSelection = () => {
  const table = equipmentTableRef.value
  if (!table) return
  const rows = table.getSelectionRows() || []
  rows.forEach((row) => {
    if (!isSelectable(row)) table.toggleRowSelection(row, false)
  })
}

const queryAvailability = async () => {
  const seq = ++availabilitySeq
  if (!props.lab?.id || !form.date || !form.startTime || !form.endTime) {
    availability.value = null
    equipmentList.value.forEach((row) => {
      row.availability = null
    })
    availabilityLoading.value = false
    return
  }
  if (form.endTime <= form.startTime) {
    availability.value = null
    availabilityLoading.value = false
    equipmentList.value.forEach((row) => {
      row.availability = null
    })
    return
  }
  availabilityLoading.value = true
  try {
    const res = await getAvailability({
      date: form.date,
      start_time: form.startTime,
      end_time: form.endTime,
      people_count: form.people_count,
      lab_id: props.lab.id,
      page: 1,
      page_size: 20
    })
    if (seq !== availabilitySeq) return
    if (res.code === 200) {
      applyAvailability(res.data?.list?.[0] || null)
    } else {
      applyAvailability(null)
    }
  } catch {
    if (seq === availabilitySeq) applyAvailability(null)
  } finally {
    if (seq === availabilitySeq) availabilityLoading.value = false
  }
}

const scheduleAvailability = () => {
  clearTimeout(availabilityTimer)
  availabilityTimer = setTimeout(queryAvailability, 300)
}

watch(() => [form.date, form.startTime, form.endTime, form.people_count], scheduleAvailability)

const handleSubmit = async () => {
  if (openStatus.value && !openStatus.value.is_open) {
    ElMessage.warning(openStatus.value.message || '当天不开放')
    return
  }
  if (availability.value && !availability.value.available) {
    ElMessage.warning(labBlockedText.value)
    return
  }
  const valid = await formRef.value.validate().catch(() => false)
  if (!valid) return

  if (form.endTime <= form.startTime) {
    ElMessage.warning('结束时间必须晚于开始时间')
    return
  }

  const rows = equipmentTableRef.value?.getSelectionRows() || []
  const blocked = rows.find((row) => !isSelectable(row))
  if (blocked) {
    ElMessage.warning(equipmentReason(blocked))
    return
  }
  const invalid = rows.find((row) => !row.usedQuantity || row.usedQuantity > quantityMax(row))
  if (invalid) {
    ElMessage.warning(`设备「${invalid.name}」使用数量超过该时段剩余`)
    return
  }

  const payload = {
    lab_id: props.lab.id,
    date: form.date,
    start_time: form.startTime,
    end_time: form.endTime,
    purpose: form.purpose,
    people_count: form.people_count,
    course: form.course.trim() || null,
    remark: form.remark || null,
    items: rows.map((r) => ({ equipment_id: r.id, quantity: r.usedQuantity }))
  }

  submitting.value = true
  try {
    const res = await createReservationApi(payload)
    if (res.code === 200) {
      ElMessage.success('申请已提交，请等待审核')
      emit('update:visible', false)
    }
  } finally {
    submitting.value = false
  }
}
</script>
