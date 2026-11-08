<template>
  <div>
    <el-card>
      <template #header>
        <div style="display: flex; justify-content: space-between; align-items: center">
          <div style="font-size: 16px; font-weight: bold">
            <span>{{ lab?.name || '实验室' }}设备列表</span>
          </div>
          <div>
            <el-button
              v-if="lab && lab.type === 'shared'"
              type="primary"
              :disabled="labDisabled"
              @click="handleReserveLab"
            >
              预约座位
            </el-button>
            <el-button @click="router.push('/manager/lablist')">返回实验室列表</el-button>
          </div>
        </div>
      </template>
      <div
        v-if="lab"
        style="
          color: #666;
          margin-bottom: 16px;
          background-color: #f4f5ff;
          padding: 10px;
          border-radius: 6px;
        "
      >
        <div style="margin-bottom: 10px">简介：{{ lab.description }}</div>
        <div>
          类型：{{ labTypeText(lab.type) }}
          <span style="margin: 0 10px">|</span>
          位置：{{ lab.location }}
          <span style="margin: 0 10px">|</span>
          容纳 {{ lab.capacity }} 人
          <span style="margin: 0 10px">|</span>
          <el-tag size="small" :type="labTodayTagType(lab)">{{ labTodayText(lab) }}</el-tag>
        </div>
        <div v-if="lab.type === 'exclusive'" class="exclusive-hint">
          ⓘ 独占实验室：请返回实验室列表预约整间，同一时段整间仅一份申请
        </div>
      </div>

      <el-table
        :header-cell-style="{ backgroundColor: '#f5f7fa', color: '#333' }"
        :data="tableData"
        style="width: 100%"
        v-loading="loading"
      >
        <el-table-column prop="img" label="图片" width="100">
          <template #default="{ row }">
            <div style="min-height: 50px; display: flex; align-items: center">
              <el-image
                v-if="row.img"
                style="display: block; width: 50px; height: 50px; border-radius: 6px"
                :src="row.img"
                :preview-src-list="[row.img]"
                :preview-teleported="true"
                alt=""
              />
            </div>
          </template>
        </el-table-column>
        <el-table-column prop="name" label="设备名称">
          <template #default="{ row }">
            {{ row.name }}
            <el-tag v-if="row.require_training" size="small" type="warning" style="margin-left: 6px">
              须培训
            </el-tag>
          </template>
        </el-table-column>

        <el-table-column prop="spec" label="型号规格" />
        <el-table-column prop="quantity" label="数量" width="80" />
        <el-table-column prop="status" label="状态" width="90">
          <template #default="{ row }">
            <el-tag :type="row.status === 1 ? 'success' : 'danger'">
              {{ row.status === 1 ? '正常' : '维修' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column v-if="lab && lab.type === 'shared'" label="操作" width="100">
          <template #default="{ row }">
            <el-button
              :disabled="labDisabled || !row.status"
              type="primary"
              text
              bg
              @click="handleReserveEquipment(row)"
            >
              预约
            </el-button>
          </template>
        </el-table-column>
      </el-table>

      <div style="margin-top: 10px; display: flex; justify-content: flex-end">
        <el-pagination
          v-model:current-page="params.page"
          v-model:page-size="params.pageSize"
          :total="total"
          background
          layout="total, prev, pager, next"
          @current-change="loadEquipment"
        />
      </div>
    </el-card>

    <reserve-dialog
      v-model:visible="reserveVisible"
      :lab="lab"
      :preselect-equipment-id="currentEquipment?.id"
    />
  </div>
</template>

<script setup>
import { getLab } from '@/api/lab'
import { labTypeText } from '@/utils/constants'
import { labTodayTagType, labTodayText } from '@/utils/format'
import { ElMessage } from 'element-plus'
import { computed, ref, reactive, onMounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { getEquipmentPageList } from '@/api/equipment'
import ReserveDialog from '@/components/ReserveDialog.vue'

const route = useRoute()
const router = useRouter()

const reserveVisible = ref(false)
const lab = ref(null)
const labDisabled = computed(() => lab.value?.status !== 1)
const currentEquipment = ref(null)
const params = {
  page: 1,
  page_size: 10,
  lab_id: Number(route.query.lab_id) // "8" -> 8
}
const loading = ref(false)
const tableData = ref([])
const total = ref(0)

const handleReserveLab = () => {
  currentEquipment.value = null
  reserveVisible.value = true
}

const handleReserveEquipment = (equipment) => {
  currentEquipment.value = equipment
  reserveVisible.value = true
}

const loadLab = async () => {
  if (!params.lab_id) {
    ElMessage.error('缺少实验室查询条件 [lab_id]')
    return
  }
  const res = await getLab(params.lab_id)
  if (res.code === 200) {
    lab.value = res.data
  }
}

// 加载设备分页数据
const loadEquipment = async () => {
  loading.value = true
  try {
    const res = await getEquipmentPageList(params)
    if (res.code === 200) {
      tableData.value = res.data?.list
      total.value = res.data?.total
    }
  } finally {
    loading.value = false
  }
}

onMounted(() => {
  loadLab()
  loadEquipment()
})
</script>

<style scoped>
.exclusive-hint {
  margin-top: 10px;
  font-size: 13px;
  color: #e6a23c;
}
</style>
