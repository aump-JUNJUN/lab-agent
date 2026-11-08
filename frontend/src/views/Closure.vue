<template>
  <div>
    <el-card>
      <template #header>
        <div style="font-size: 16px; font-weight: bold"><span>临时闭馆</span></div>
      </template>

      <div style="margin-bottom: 10px; display: flex; flex-wrap: wrap; gap: 8px">
        <el-select
          v-model="params.lab_id"
          placeholder="全部实验室"
          clearable
          style="width: 180px"
          @change="handleSearch"
          @clear="handleSearch"
        >
          <el-option v-for="lab in labOptions" :key="lab.id" :value="lab.id" :label="lab.name" />
        </el-select>
        <el-date-picker
          v-model="dateRange"
          type="daterange"
          value-format="YYYY-MM-DD"
          start-placeholder="开始日期"
          end-placeholder="结束日期"
          style="width: 260px"
          @change="handleSearch"
        />
        <el-button type="primary" @click="handleSearch">查询</el-button>
        <el-button @click="handleReset">重置</el-button>
        <el-button type="success" @click="handleCreate">新增闭馆</el-button>
      </div>

      <el-table
        :header-cell-style="{ backgroundColor: '#f5f7fa', color: '#333' }"
        :data="tableData"
        style="width: 100%"
        v-loading="loading"
      >
        <el-table-column prop="lab_name" label="实验室" width="180" />
        <el-table-column prop="date" label="闭馆日期" width="120" />
        <el-table-column prop="reason" label="闭馆原因" show-overflow-tooltip />
        <el-table-column prop="creator_name" label="登记人" width="120" />
        <el-table-column label="登记时间" width="180">
          <template #default="{ row }">{{ formatDateTime(row.create_time) }}</template>
        </el-table-column>
        <el-table-column label="操作" width="90">
          <template #default="{ row }">
            <el-button type="danger" text bg @click="handleDelete(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>

      <div style="margin-top: 10px; display: flex; justify-content: flex-end">
        <el-pagination
          v-model:current-page="params.page"
          v-model:page-size="params.page_size"
          :total="total"
          background
          layout="total, prev, pager, next"
          @current-change="load"
        />
      </div>
    </el-card>

    <el-dialog v-model="dialogVisible" title="登记临时闭馆" width="480">
      <el-form ref="formRef" :model="form" :rules="rules" label-width="90px">
        <el-form-item label="实验室" prop="lab_id">
          <el-select v-model="form.lab_id" placeholder="请选择实验室" style="width: 100%">
            <el-option
              v-for="lab in labOptions"
              :key="lab.id"
              :value="lab.id"
              :label="lab.name"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="闭馆日期" prop="date">
          <el-date-picker
            v-model="form.date"
            type="date"
            value-format="YYYY-MM-DD"
            :disabled-date="disabledDate"
            placeholder="请选择日期"
            style="width: 100%"
          />
        </el-form-item>
        <el-form-item label="闭馆原因" prop="reason">
          <el-input
            v-model="form.reason"
            type="textarea"
            :rows="3"
            maxlength="255"
            show-word-limit
            placeholder="请输入闭馆原因（必填）"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="submitting" @click="handleSubmit">确定</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { createClosureApi, deleteClosureApi, getClosurePageList } from '@/api/closure'
import { getLabPageList } from '@/api/lab'
import { ElMessage, ElMessageBox } from 'element-plus'
import { onMounted, reactive, ref } from 'vue'

const loading = ref(false)
const tableData = ref([])
const total = ref(0)
const labOptions = ref([])
const dateRange = ref([])
const params = reactive({
  page: 1,
  page_size: 10,
  lab_id: null
})

const dialogVisible = ref(false)
const submitting = ref(false)
const formRef = ref()
const form = reactive({ lab_id: null, date: '', reason: '' })

const rules = {
  lab_id: [{ required: true, message: '请选择实验室', trigger: 'change' }],
  date: [{ required: true, message: '请选择闭馆日期', trigger: 'change' }],
  reason: [
    { required: true, message: '请输入闭馆原因', trigger: 'blur' },
    {
      validator: (rule, value, callback) => {
        if (!value || !value.trim()) return callback(new Error('请输入闭馆原因'))
        if (value.trim().length > 255) return callback(new Error('原因不能超过 255 字'))
        callback()
      },
      trigger: 'blur'
    }
  ]
}

const formatDateTime = (value) => {
  if (!value) return '-'
  return String(value).replace('T', ' ').slice(0, 19)
}

const loadLabOptions = async () => {
  const res = await getLabPageList({ page: 1, page_size: 1000 })
  if (res.code === 200) labOptions.value = res.data?.list || []
}

const load = async () => {
  loading.value = true
  try {
    const res = await getClosurePageList({
      ...params,
      date_from: dateRange.value?.[0] || undefined,
      date_to: dateRange.value?.[1] || undefined
    })
    if (res.code === 200) {
      tableData.value = res.data?.list || []
      total.value = res.data?.total || 0
    }
  } finally {
    loading.value = false
  }
}

const handleSearch = () => {
  params.page = 1
  load()
}

const handleReset = () => {
  params.lab_id = null
  dateRange.value = []
  handleSearch()
}

const handleCreate = () => {
  Object.assign(form, { lab_id: null, date: '', reason: '' })
  formRef.value?.clearValidate()
  dialogVisible.value = true
}

const disabledDate = (time) => {
  const today = new Date()
  today.setHours(0, 0, 0, 0)
  return time.getTime() < today.getTime()
}

const handleSubmit = async () => {
  const valid = await formRef.value.validate().catch(() => false)
  if (!valid) return
  submitting.value = true
  try {
    const res = await createClosureApi({
      lab_id: form.lab_id,
      date: form.date,
      reason: form.reason.trim()
    })
    if (res.code === 200) {
      const count = res.data?.cancelled_count || 0
      ElMessage.success(count > 0 ? `登记成功，已取消 ${count} 条未开始的申请` : '登记成功')
      dialogVisible.value = false
      load()
    }
  } finally {
    submitting.value = false
  }
}

const handleDelete = (row) => {
  ElMessageBox.confirm(
    `确认删除 ${row.lab_name} ${row.date} 的闭馆记录？已取消的申请不会恢复。`,
    '确认删除',
    { type: 'warning' }
  )
    .then(async () => {
      const res = await deleteClosureApi(row.id)
      if (res.code === 200) {
        ElMessage.success('删除成功')
        load()
      }
    })
    .catch(() => {})
}

onMounted(() => {
  loadLabOptions()
  load()
})
</script>
