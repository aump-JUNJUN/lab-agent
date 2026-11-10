<template>
  <div>
    <el-card>
      <template #header>
        <div style="font-size: 16px; font-weight: bold">
          <span>预约审核</span>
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
        <el-table-column type="expand" width="40">
          <template #default="{ row }">
            <div class="detail-panel">
              <div><span class="label">课程/课题：</span>{{ row.course || '-' }}</div>
              <div><span class="label">设备明细：</span>{{ formatEquipmentItems(row.items) }}</div>
              <div><span class="label">备注：</span>{{ row.remark || '-' }}</div>
              <div v-if="row.status === 2">
                <span class="label">拒绝原因：</span>{{ row.reason || '-' }}
              </div>
              <div v-if="row.status === 3">
                <span class="label">取消来源：</span>{{ cancelSourceText(row.cancel_source) }}
                <span v-if="row.reason">（{{ row.reason }}）</span>
              </div>
              <div v-if="row.check_in_time">
                <span class="label">签到时间：</span>{{ formatDateTime(row.check_in_time) }}
              </div>
              <div v-if="row.check_out_time">
                <span class="label">签退时间：</span>{{ formatDateTime(row.check_out_time) }}
              </div>
              <div v-if="row.usage_note">
                <span class="label">使用备注：</span>{{ row.usage_note }}
              </div>
              <div v-if="row.auto_closed === 1">
                <span class="label">收口方式：</span>超时未签退，系统自动结束
              </div>
              <div v-if="row.status === 7">
                <span class="label">结果：</span>爽约
              </div>
              <div v-if="row.status === 7">
                <span class="label">核销状态：</span>
                {{ row.no_show_voided === 1 ? '已核销' : '未核销' }}
              </div>
              <div v-if="row.void_reason">
                <span class="label">核销原因：</span>{{ row.void_reason }}
              </div>
              <div v-if="row.voided_by_name">
                <span class="label">核销人：</span>{{ row.voided_by_name }}
              </div>
              <div v-if="row.voided_at">
                <span class="label">核销时间：</span>{{ formatDateTime(row.voided_at) }}
              </div>
            </div>
          </template>
        </el-table-column>
        <el-table-column prop="user_name" label="预约人" width="90" />
        <el-table-column prop="lab_name" label="实验室" width="130" />
        <el-table-column label="用途" width="90">
          <template #default="{ row }">
            {{ purposeText(row.purpose) }}
          </template>
        </el-table-column>
        <el-table-column prop="people_count" label="人数" width="70" />
        <el-table-column prop="date" label="日期" width="110" />
        <el-table-column label="时段" width="130">
          <template #default="{ row }"> {{ row.start_time }} - {{ row.end_time }} </template>
        </el-table-column>
        <el-table-column label="剩余空位" width="100">
          <template #default="{ row }">
            <el-tag
              v-if="row.remaining_seats !== null && row.remaining_seats !== undefined"
              :type="row.remaining_seats > 0 ? 'success' : 'danger'"
              size="small"
            >
              剩余 {{ row.remaining_seats }} 座
            </el-tag>
            <span v-else>-</span>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="90">
          <template #default="{ row }">
            <el-tag :type="statusTagType(row.status)">{{ statusText(row.status) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="160">
          <template #default="{ row }">
            <template v-if="row.status === 0">
              <el-button type="success" text bg @click="handleApprove(row)">通过</el-button>
              <el-button type="danger" text bg @click="handleReject(row)">拒绝</el-button>
            </template>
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
import { auditReservationApi, getReservationPageList } from '@/api/reservation'
import {
  STATUS_OPTIONS,
  cancelSourceText,
  purposeText,
  statusTagType,
  statusText
} from '@/utils/constants'
import { formatEquipmentItems } from '@/utils/format'
import { ref, reactive, onMounted } from 'vue'
import { ElMessageBox, ElMessage } from 'element-plus'

const loading = ref(false)
const tableData = ref([])
const params = reactive({
  page: 1,
  page_size: 10,
  status: 0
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

const handleApprove = (row) => {
  ElMessageBox.confirm(`通过 [${row.user_name}] 的申请？`, '审核', {
    type: 'warning'
  })
    .then(async () => {
      const res = await auditReservationApi(row.id, 1)
      if (res.code === 200) {
        ElMessage.success('审核通过')
        load()
      }
    })
    .catch(() => {})
}

const handleReject = (row) => {
  ElMessageBox.prompt(`拒绝 [${row.user_name}] 的申请，请填写原因`, '拒绝申请', {
    inputType: 'textarea',
    inputPlaceholder: '请输入拒绝原因（必填，最多 255 字）',
    inputValidator: (value) => {
      const reason = (value || '').trim()
      if (!reason) return '拒绝必须填写原因'
      if (reason.length > 255) return '原因不能超过 255 字'
      return true
    },
    confirmButtonText: '确认拒绝',
    cancelButtonText: '取消',
    type: 'warning'
  })
    .then(async ({ value }) => {
      const res = await auditReservationApi(row.id, 2, value.trim())
      if (res.code === 200) {
        ElMessage.success('已拒绝')
        load()
      }
    })
    .catch(() => {})
}

const formatDateTime = (value) => String(value).replace('T', ' ').slice(0, 16)

const handleSearch = () => {
  params.page = 1
  load()
}

onMounted(() => {
  load()
})
</script>

<style scoped>
.detail-panel {
  padding: 4px 16px 4px 56px;
  line-height: 26px;
  font-size: 13px;
  color: #606266;
}
.detail-panel .label {
  color: #909399;
}
</style>
