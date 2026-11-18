<template>
  <ul v-if="todos.length" style="margin: 8px 0 0; padding-left: 18px; font-size: 12px; line-height: 1.6">
    <li
      v-for="item in todos"
      :key="item.id"
      :style="{
        color: item.status === 'cancelled' ? '#c0c4cc' : '#606266',
        textDecoration: item.status === 'cancelled' ? 'line-through' : 'none'
      }"
    >
      <span style="margin-right: 6px">{{ mark(item.status) }}</span>{{ item.content }}
    </li>
  </ul>
</template>

<script setup>
defineProps({
  todos: { type: Array, default: () => [] }
})

const mark = (status) => {
  if (status === 'completed') return '✓'
  if (status === 'in_progress') return '→'
  if (status === 'cancelled') return '×'
  return '○'
}
</script>
