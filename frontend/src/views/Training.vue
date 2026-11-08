<template>
  <div>
    <el-card>
      <template #header>
        <div style="font-size: 16px; font-weight: bold"><span>培训记录</span></div>
      </template>

      <div style="margin-bottom: 10px; display: flex; flex-wrap: wrap; gap: 8px">
        <el-select
          v-model="params.user_id"
          placeholder="全部用户"
          clearable
          filterable
          style="width: 180px"
          @change="handleSearch"
          @clear="handleSearch"
        >
          <el-option
            v-for="user in userOptions"
            :key="user.id"
            :value="user.id"
            :label="`${user.name}（${user.username}）`"
          />
        </el-select>

        <el-select
          v-model="params.equipment_id"
          placeholder="全部设备"
          clearable
          filterable
          style="width: 220px"
          @change="handleSearch"
          @clear="handleSearch"
        >
          <el-option
            v-for="item in equipmentOptions"
            :key="item.id"
            :value="item.id"
            :label="`${item.lab_name || ''} / ${item.name}`"
          />
        </el-select>

        <el-select
          v-model="params.status"
          placeholder="全部状态"
          clearable
          style="width: 140px"
          @change="handleSearch"
          @clear="handleSearch"
        >
          <el-option
            v-for="opt in TRAINING_FILTER_OPTIONS"
            :key="opt.value"
            :value="opt.value"
            :label="opt.label"
          />
        </el-select>

        <el-button type="primary" @click="handleSearch">查询</el-button>
        <el-button @click="handleReset">重置</el-button>
        <el-button type="success" @click="handleCreate">登记培训</el-button>
      </div>

      <el-table
        :header-cell-style="{ backgroundColor: '#f5f7fa', color: '#333' }"
        :data="tableData"
        style="width: 100%"
        v-loading="loading"
      >
        <el-table-column prop="user_name" label="用户" width="110" />
        <el-table-column prop="equipment_name" label="设备" width="150" />
        <el-table-column prop="lab_name" label="实验室" width="150" />
        <el-table-column prop="passed_at" label="通过日期" width="110" />
        <el-table-column prop="expires_at" label="失效日期" width="110" />
        <el-table-column label="状态" width="90">
          <template #default="{ row }">
            <el-tag :type="trainingStatusTagType(row.status)">
              {{ trainingStatusText(row.status) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="remark" label="备注" show-overflow-tooltip />
        <el-table-column prop="creator_name" label="登记人" width="100" />
        <el-table-column label="操作" width="150">
          <template #default="{ row }">
            <el-button type="primary" text bg @click="handleEdit(row)">编辑</el-button>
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

    <el-dialog v-model="dialogVisible" :title="form.id ? '编辑培训' : '登记培训'" width="480">
      <el-form ref="formRef" :rules="rules" :model="form" label-width="90px">
        <el-form-item label="用户" prop="user_id">
          <el-select
            v-model="form.user_id"
            :disabled="!!form.id"
            filterable
            placeholder="请选择用户"
            style="width: 100%"
          >
            <el-option
              v-for="user in userOptions"
              :key="user.id"
              :value="user.id"
              :label="`${user.name}（${user.username}）`"
            />
          </el-select>
        </el-form-item>

        <el-form-item label="设备" prop="equipment_id">
          <el-select
            v-model="form.equipment_id"
            :disabled="!!form.id"
            filterable
            placeholder="请选择设备"
            style="width: 100%"
          >
            <el-option
              v-for="item in equipmentOptions"
              :key="item.id"
              :value="item.id"
              :label="`${item.lab_name || ''} / ${item.name}`"
            />
          </el-select>
        </el-form-item>

        <el-form-item label="通过日期" prop="passed_at">
          <el-date-picker
            v-model="form.passed_at"
            type="date"
            value-format="YYYY-MM-DD"
            placeholder="请选择通过日期"
            style="width: 100%"
            @change="handlePassedAtChange"
          />
        </el-form-item>

        <el-form-item label="失效日期" prop="expires_at">
          <el-date-picker
            v-model="form.expires_at"
            type="date"
            value-format="YYYY-MM-DD"
            placeholder="请选择失效日期"
            style="width: 100%"
          />
        </el-form-item>

        <el-form-item label="备注">
          <el-input
            v-model="form.remark"
            type="textarea"
            :rows="3"
            maxlength="255"
            show-word-limit
            placeholder="选填"
          />
        </el-form-item>
      </el-form>

      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="formLoading" @click="handleSave">确定</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { getEquipmentPageList } from '@/api/equipment'
import {
  createTrainingApi,
  deleteTrainingApi,
  getTrainingPageList,
  updateTrainingApi
} from '@/api/training'
import { getUserPageList } from '@/api/user'
import { TRAINING_FILTER_OPTIONS, trainingStatusTagType, trainingStatusText } from '@/utils/constants'
import { addOneYear } from '@/utils/format'
import { ElMessage, ElMessageBox } from 'element-plus'
import { onMounted, reactive, ref } from 'vue'

const loading = ref(false)
const tableData = ref([])
const total = ref(0)
const userOptions = ref([])
const equipmentOptions = ref([])

const params = reactive({
  page: 1,
  page_size: 10,
  user_id: null,
  equipment_id: null,
  status: null
})

const dialogVisible = ref(false)
const formLoading = ref(false)
const formRef = ref()
const form = reactive({
  id: null,
  user_id: null,
  equipment_id: null,
  passed_at: '',
  expires_at: '',
  remark: ''
})

const validateExpires = (rule, value, callback) => {
  if (!value) return callback(new Error('请选择失效日期'))
  if (form.passed_at && value < form.passed_at) {
    return callback(new Error('失效日期不能早于通过日期'))
  }
  callback()
}

const rules = {
  user_id: [{ required: true, message: '请选择用户', trigger: 'change' }],
  equipment_id: [{ required: true, message: '请选择设备', trigger: 'change' }],
  passed_at: [{ required: true, message: '请选择通过日期', trigger: 'change' }],
  expires_at: [{ validator: validateExpires, trigger: 'change' }]
}

const load = async () => {
  loading.value = true
  try {
    const res = await getTrainingPageList(params)
    if (res.code === 200) {
      tableData.value = res.data?.list || []
      total.value = res.data?.total || 0
    }
  } finally {
    loading.value = false
  }
}

const loadOptions = async () => {
  const [users, equipment] = await Promise.all([
    getUserPageList({ page: 1, page_size: 1000 }),
    getEquipmentPageList({ page: 1, page_size: 1000 })
  ])
  if (users.code === 200) userOptions.value = users.data?.list || []
  if (equipment.code === 200) equipmentOptions.value = equipment.data?.list || []
}

const handleSearch = () => {
  params.page = 1
  load()
}

const handleReset = () => {
  params.user_id = null
  params.equipment_id = null
  params.status = null
  handleSearch()
}

const resetForm = () => {
  Object.assign(form, {
    id: null,
    user_id: null,
    equipment_id: null,
    passed_at: '',
    expires_at: '',
    remark: ''
  })
  formRef.value?.clearValidate()
}

const handleCreate = () => {
  resetForm()
  dialogVisible.value = true
}

const handleEdit = (row) => {
  resetForm()
  Object.assign(form, {
    id: row.id,
    user_id: row.user_id,
    equipment_id: row.equipment_id,
    passed_at: row.passed_at,
    expires_at: row.expires_at,
    remark: row.remark || ''
  })
  dialogVisible.value = true
}

const handlePassedAtChange = (value) => {
  if (!form.id && value) {
    form.expires_at = addOneYear(value)
  }
  formRef.value?.clearValidate('expires_at')
}

const handleSave = async () => {
  const valid = await formRef.value.validate().catch(() => false)
  if (!valid) return

  formLoading.value = true
  try {
    const editing = !!form.id
    const payload = {
      passed_at: form.passed_at,
      expires_at: form.expires_at,
      remark: form.remark.trim() || null
    }
    const res = editing
      ? await updateTrainingApi(form.id, payload)
      : await createTrainingApi({
          user_id: form.user_id,
          equipment_id: form.equipment_id,
          ...payload
        })
    if (res.code === 200) {
      dialogVisible.value = false
      ElMessage.success(editing ? '修改成功' : '登记成功')
      load()
    }
  } finally {
    formLoading.value = false
  }
}

const handleDelete = (row) => {
  ElMessageBox.confirm(
    `确认删除 ${row.user_name || '该用户'} 在「${row.equipment_name || '该设备'}」上的培训记录？已有预约不会因此取消。`,
    '确认删除',
    { type: 'warning' }
  )
    .then(async () => {
      const res = await deleteTrainingApi(row.id)
      if (res.code === 200) {
        ElMessage.success('删除成功')
        load()
      }
    })
    .catch(() => {})
}

onMounted(() => {
  loadOptions()
  load()
})
</script>
