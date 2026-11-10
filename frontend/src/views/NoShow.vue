<template>
  <div>
    <el-card>
      <template #header>
        <div style="font-size: 16px; font-weight: bold">
          <span>爽约管理</span>
        </div>
      </template>
      <div style="margin-bottom: 10px">
        <el-select
          v-model="params.no_show_voided"
          placeholder="核销状态"
          style="width: 200px; margin-right: 8px"
          clearable
          @change="handleSearch"
          @clear="handleClearVoided"
        >
          <el-option :value="0" label="未核销" />
          <el-option :value="1" label="已核销" />
        </el-select>
        <el-button type="primary" @click="handleSearch">查询</el-button>
      </div>
      <el-table
        :header-cell-style="{ backgroundColor: '#f5f7fa', color: '#333' }"
        :data="tableData"
        style="width: 100%"
        v-loading="loading"
      >
        <el-table-column prop="user_name" label="预约人" width="90" />
        <el-table-column prop="lab_name" label="实验室" width="130" />
        <el-table-column label="用途" width="90">
          <template #default="{ row }">
            {{ purposeText(row.purpose) }}
          </template>
        </el-table-column>
        <el-table-column prop="date" label="日期" width="110" />
        <el-table-column label="时段" width="130">
          <template #default="{ row }"> {{ row.start_time }} - {{ row.end_time }} </template>
        </el-table-column>
        <el-table-column label="核销状态" width="100">
          <template #default="{ row }">
            <el-tag :type="row.no_show_voided === 1 ? 'success' : 'danger'" size="small">
              {{ row.no_show_voided === 1 ? '已核销' : '未核销' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="void_reason" label="核销原因" show-overflow-tooltip />
        <el-table-column prop="voided_by_name" label="核销人" width="90">
          <template #default="{ row }">{{ row.voided_by_name || '-' }}</template>
        </el-table-column>
        <el-table-column label="核销时间" width="150">
          <template #default="{ row }">
            {{ row.voided_at ? formatDateTime(row.voided_at) : '-' }}
          </template>
        </el-table-column>
        <el-table-column label="操作" width="100">
          <template #default="{ row }">
            <el-button
              v-if="row.no_show_voided === 0"
              type="danger"
              text
              bg
              @click="handleVoid(row)"
            >
              核销
            </el-button>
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
  </div>
</template>

<script setup>
import { getReservationPageList, voidNoShowReservation } from '@/api/reservation'
import { purposeText } from '@/utils/constants'
import { ref, reactive, onMounted } from 'vue'
import { ElMessageBox, ElMessage } from 'element-plus'

const loading = ref(false)
const tableData = ref([])
const total = ref(0)
const params = reactive({
  page: 1,
  page_size: 10,
  status: 7,
  no_show_voided: 0
})

const load = async () => {
  loading.value = true
  try {
    const res = await getReservationPageList(params)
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

const handleClearVoided = () => {
  params.no_show_voided = null
  handleSearch()
}

const handleVoid = (row) => {
  ElMessageBox.prompt(`核销 [${row.user_name}] 的爽约记录，请填写原因`, '爽约核销', {
    inputType: 'textarea',
    inputPlaceholder: '请输入核销原因（必填，最多 255 字）',
    inputValidator: (value) => {
      const reason = (value || '').trim()
      if (!reason) return '核销必须填写原因'
      if (reason.length > 255) return '原因不能超过 255 字'
      return true
    },
    confirmButtonText: '确认核销',
    cancelButtonText: '取消',
    type: 'warning'
  })
    .then(async ({ value }) => {
      const res = await voidNoShowReservation(row.id, value.trim())
      if (res.code === 200) {
        ElMessage.success('核销成功')
        load()
      }
    })
    .catch(() => {})
}

const formatDateTime = (value) => String(value).replace('T', ' ').slice(0, 16)

onMounted(() => {
  load()
})
</script>
