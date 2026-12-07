<script setup>
import { computed } from 'vue'

//: 轻量柱状图：不引入图表库，柱高按最大值归一化，hover 用 title 提示。
const props = defineProps({
  items: { type: Array, default: () => [] },
  height: { type: Number, default: 140 },
})

const max = computed(() =>
  Math.max(1, ...props.items.map((item) => Number(item.value) || 0)),
)

function barHeight(value) {
  return `${((Number(value) || 0) / max.value) * 100}%`
}
</script>

<template>
  <div class="bar-chart">
    <div class="bar-chart__plot" :style="{ height: `${height}px` }">
      <div
        v-for="(item, index) in items"
        :key="index"
        class="bar-chart__col"
        :title="item.hint"
      >
        <div
          class="bar-chart__bar"
          :class="{ 'is-empty': !Number(item.value) }"
          :style="{ height: barHeight(item.value) }"
        />
      </div>
    </div>
    <div class="bar-chart__axis">
      <span
        v-for="(item, index) in items"
        :key="index"
        class="bar-chart__tick"
      >{{ item.label }}</span>
    </div>
  </div>
</template>

<style scoped>
.bar-chart__plot {
  display: flex;
  align-items: flex-end;
  gap: 2px;
}

.bar-chart__col {
  flex: 1;
  display: flex;
  align-items: flex-end;
  height: 100%;
  min-width: 0;
}

.bar-chart__bar {
  width: 100%;
  min-height: 2px;
  border-radius: 2px 2px 0 0;
  background: var(--el-color-primary);
  transition: height 0.2s ease;
}

.bar-chart__bar.is-empty {
  background: var(--el-border-color-lighter);
}

.bar-chart__axis {
  display: flex;
  gap: 2px;
  margin-top: 6px;
}

.bar-chart__tick {
  flex: 1;
  min-width: 0;
  text-align: center;
  font-size: 10px;
  color: var(--el-text-color-secondary);
  white-space: nowrap;
  overflow: hidden;
}
</style>
