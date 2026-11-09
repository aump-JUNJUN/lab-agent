<template>
  <div>
    <el-card>
      <template #header>
        <div style="font-size: 16px; font-weight: bold">
          <span>我的预约记录</span>
        </div>
      </template>
      <div style="margin-bottom: 10px">
        <el-select
          v-model="params.status"
          placeholder="请选择状态"
          style="width: 200px; margin-right: 8px"
          clearable
          @change="handleSearch"
          @clear="handleSearch"
        >
          <el-option
            v-for="opt in STATUS_OPTIONS"
            :key="opt.value"
            :value="opt.value"
            :label="opt.label"
          />
        </el-select>
        <el-button type="primary" @click="handleSearch">查询</el-button>
      </div>
      <el-table
        :header-cell-style="{ backgroundColor: '#f5f7fa', color: '#333' }"
        :data="tableData"
        style="width: 100%"
        v-loading="loading"
      >
        <el-table-column prop="lab_name" label="实验室" />
        <el-table-column label="用途">
          <template #default="{ row }">
            {{ purposeText(row.purpose) }}
          </template>
        </el-table-column>
        <el-table-column prop="people_count" label="人数" />
        <el-table-column label="设备" show-overflow-tooltip>
          <template #default="{ row }">
            {{ formatEquipmentItems(row.items) }}
          </template>
        </el-table-column>
        <el-table-column prop="date" label="日期" />
        <el-table-column label="时段">
          <template #default="{ row }"> {{ row.start_time }} - {{ row.end_time }} </template>
        </el-table-column>
        <el-table-column prop="remark" label="备注" show-overflow-tooltip />
        <el-table-column label="状态" width="170">
          <template #default="{ row }">
            <el-tag :type="statusTagType(row.status)">{{ statusText(row.status) }}</el-tag>
            <div
              v-if="row.status === 3 && row.cancel_source"
              class="cancel-source"
              :title="row.reason || ''"
            >
              {{ cancelSourceText(row.cancel_source) }}
            </div>
            <el-tooltip
              v-if="row.status === 2 && row.reason"
              :content="row.reason"
              placement="top"
            >
              <div class="reason-ellipsis">{{ row.reason }}</div>
            </el-tooltip>
            <div v-if="row.check_in_time" class="check-in-time">
              签到时间：{{ formatCheckInTime(row.check_in_time) }}
            </div>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="100">
          <template #default="{ row }">
            <el-button v-if="row.status === 0" type="danger" text bg @click="handleCancel(row)">
              取消
            </el-button>
            <el-button
              v-if="canCheckIn(row)"
              type="success"
              size="small"
              @click="handleCheckIn(row)"
            >
              签到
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
import { cancelReservationApi, checkInReservation, getReservationPageList } from '@/api/reservation'
import {
  STATUS_OPTIONS,
  cancelSourceText,
  purposeText,
  statusTagType,
  statusText
} from '@/utils/constants'
import { formatEquipmentItems } from '@/utils/format'
import { useUser } from '@/utils/user'
import { ref, reactive, onMounted, onBeforeUnmount } from 'vue'
import { ElMessageBox, ElMessage } from 'element-plus'

const CHECKIN_WINDOW_MINUTES = 15
const { userInfo } = useUser()
const now = ref(Date.now())
let timer = null

const loading = ref(false)
const tableData = ref([])
const params = reactive({
  page: 1,
  page_size: 10,
  status: null
})
const total = ref(0)

const load = async () => {
  loading.value = true
  try {
    const res = await getReservationPageList(params)
    if (res.code === 200) {
      tableData.value = res.data?.list
      total.value = res.data?.total
    }
  } finally {
    loading.value = false
  }
}

const handleCancel = (row) => {
  ElMessageBox.confirm(`确认取消 [${row.lab_name}] 的申请？`, '确认取消', {
    type: 'warning'
  })
    .then(async () => {
      const res = await cancelReservationApi(row.id)
      if (res.code === 200) {
        ElMessage.success('取消申请成功')
        load()
      }
    })
    .catch(() => {})
}

const handleSearch = () => {
  params.page = 1
  load()
}

const checkInStart = (row) => new Date(`${row.date}T${row.start_time}:00`).getTime()

const checkInDeadline = (row) => {
  const start = checkInStart(row)
  const end = new Date(`${row.date}T${row.end_time}:00`).getTime()
  return Math.min(start + CHECKIN_WINDOW_MINUTES * 60 * 1000, end)
}

const canCheckIn = (row) => {
  return (
    row.user_id === userInfo.value?.id &&
    row.status === 1 &&
    now.value >= checkInStart(row) &&
    now.value <= checkInDeadline(row)
  )
}

const formatCheckInTime = (value) => String(value).replace('T', ' ').slice(0, 16)

const handleCheckIn = async (row) => {
  try {
    await ElMessageBox.confirm('确认已到场并签到？', '签到确认', { type: 'warning' })
  } catch {
    return
  }
  const res = await checkInReservation(row.id)
  if (res.code === 200) {
    ElMessage.success('签到成功')
    load()
  }
}

onMounted(() => {
  load()
  timer = setInterval(() => {
    now.value = Date.now()
  }, 30 * 1000)
})

onBeforeUnmount(() => {
  if (timer) clearInterval(timer)
})
</script>

<style scoped>
.cancel-source {
  margin-top: 4px;
  font-size: 12px;
  color: #909399;
  cursor: default;
}
.check-in-time {
  margin-top: 4px;
  font-size: 12px;
  color: #67c23a;
}
.reason-ellipsis {
  margin-top: 4px;
  max-width: 130px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12px;
  color: #f56c6c;
  cursor: default;
}
</style>
