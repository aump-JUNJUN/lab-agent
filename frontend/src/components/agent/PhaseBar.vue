<template>
  <div style="display: flex; align-items: center; gap: 4px; flex-wrap: wrap">
    <template v-for="(step, index) in steps" :key="step.key">
      <span
        :style="{
          fontSize: '12px',
          padding: '2px 8px',
          borderRadius: '10px',
          background: index === current ? '#409eff' : index < current ? '#e1f3d8' : '#f0f2f5',
          color: index === current ? '#fff' : index < current ? '#67c23a' : '#909399'
        }"
      >{{ step.label }}</span>
      <span v-if="index < steps.length - 1" style="color: #dcdfe6">→</span>
    </template>
  </div>
</template>

<script setup>
import { computed } from 'vue'

const props = defineProps({
  phase: { type: String, default: '' }
})

const steps = [
  { key: 'thinking', label: '思考' },
  { key: 'planning', label: '规划' },
  { key: 'executing', label: '执行' },
  { key: 'reviewing', label: '审查' },
  { key: 'result', label: '完成' }
]

const current = computed(() => {
  const index = steps.findIndex(step => step.key === props.phase)
  return index < 0 ? 0 : index
})
</script>
