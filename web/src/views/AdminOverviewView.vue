<script setup>
import { computed, onMounted, ref } from 'vue'

import { api, errorMessage } from '@/api/client'
import BarChart from '@/components/BarChart.vue'
import { t } from '@/i18n'

const data = ref(null)
const loading = ref(false)

async function load() {
  loading.value = true
  try {
    data.value = await api.get('/overview')
  } catch (error) {
    ElMessage.error(errorMessage(error, t('adminOverview.loadFailed')))
  } finally {
    loading.value = false
  }
}

function fmtBytes(bytes) {
  if (bytes == null) return '—'
  if (bytes === 0) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let i = 0
  let v = bytes
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024
    i++
  }
  return `${v.toFixed(i ? 1 : 0)} ${units[i]}`
}

//: ``day`` 是 UTC 零点时间戳（秒），这里转成用户本地时区的月-日标签。
function fmtDay(ts) {
  const date = new Date(Number(ts) * 1000)
  const month = String(date.getMonth() + 1).padStart(2, '0')
  const day = String(date.getDate()).padStart(2, '0')
  return `${month}-${day}`
}

const trend = computed(() => data.value?.metrics?.trend || { days: 0, uploads: [], proxied: [] })

//: 柱状图按天排列，日期标签稀疏显示以免 30 个刻度挤成一团。
function sparseLabels(entries) {
  const total = entries.length
  const step = Math.max(1, Math.ceil(total / 8))
  return entries.map((entry, index) =>
    index === 0 || index === total - 1 || index % step === 0 ? fmtDay(entry.day) : '',
  )
}

const uploadTrend = computed(() => {
  const uploads = trend.value.uploads || []
  const labels = sparseLabels(uploads)
  return uploads.map((entry, index) => ({
    value: entry.count,
    hint: `${fmtDay(entry.day)} · ${t('adminOverview.trendBarCount', { n: entry.count })} · ${fmtBytes(entry.bytes)}`,
    label: labels[index],
  }))
})

const proxiedTrend = computed(() => {
  const proxied = trend.value.proxied || []
  const labels = sparseLabels(proxied)
  return proxied.map((entry, index) => ({
    value: entry.bytes,
    hint: `${fmtDay(entry.day)} · ${fmtBytes(entry.bytes)}`,
    label: labels[index],
  }))
})

const uploadsTotal = computed(() =>
  (trend.value.uploads || []).reduce((sum, entry) => sum + Number(entry.count || 0), 0),
)
const uploadsBytes = computed(() =>
  (trend.value.uploads || []).reduce((sum, entry) => sum + Number(entry.bytes || 0), 0),
)
const proxiedTotal = computed(() =>
  (trend.value.proxied || []).reduce((sum, entry) => sum + Number(entry.bytes || 0), 0),
)
const proxiedToday = computed(() => {
  const proxied = trend.value.proxied || []
  return proxied.length ? Number(proxied[proxied.length - 1].bytes || 0) : 0
})

onMounted(load)
</script>

<template>
  <div v-loading="loading" class="page">
    <div class="page__header">
      <h2 class="page__title">
        {{ t('adminOverview.title') }}
        <el-tag v-if="data" size="small" effect="plain" class="ip-tag">{{ data.client.ip }}</el-tag>
      </h2>
      <el-button @click="load">{{ t('common.refresh') }}</el-button>
    </div>

    <template v-if="data">
      <!-- 站点状态 -->
      <el-card class="section-card">
        <template #header>
          <span class="section-title">{{ t('adminOverview.siteStatus') }}</span>
        </template>
        <el-row :gutter="12">
          <el-col :span="6">
            <div class="kv-chip">
              <el-tag :type="data.site_status.upload_enabled ? 'success' : 'danger'" effect="dark">
                {{ data.site_status.upload_enabled ? t('common.yes') : t('common.no') }}
              </el-tag>
              <span class="kv-chip__label">{{ t('adminOverview.uploadEnabled') }}</span>
            </div>
          </el-col>
          <el-col :span="6">
            <div class="kv-chip">
              <el-tag :type="data.site_status.allow_register ? 'success' : 'danger'" effect="dark">
                {{ data.site_status.allow_register ? t('common.yes') : t('common.no') }}
              </el-tag>
              <span class="kv-chip__label">{{ t('adminOverview.allowRegister') }}</span>
            </div>
          </el-col>
          <el-col :span="6">
            <div class="kv-chip">
              <el-tag :type="data.site_status.plaza_enabled ? 'success' : 'info'" effect="dark">
                {{ data.site_status.plaza_enabled ? t('common.yes') : t('common.no') }}
              </el-tag>
              <span class="kv-chip__label">{{ t('adminOverview.plazaEnabled') }}</span>
            </div>
          </el-col>
          <el-col :span="6">
            <div class="kv-chip">
              <el-tag type="warning" effect="dark">{{ data.site_status.link_mode }}</el-tag>
              <span class="kv-chip__label">{{ t('adminOverview.linkMode') }}</span>
            </div>
          </el-col>
        </el-row>
      </el-card>

      <!-- 业务指标 -->
      <el-card class="section-card">
        <template #header>
          <span class="section-title">{{ t('adminOverview.businessMetrics') }}</span>
        </template>
        <el-row :gutter="12">
          <el-col :span="6">
            <div class="metric-card">
              <div class="metric-card__value">{{ data.metrics.users.total }}</div>
              <div class="metric-card__label">{{ t('adminOverview.users') }}</div>
              <div class="metric-card__sub">
                {{ t('adminOverview.usersActive', { n: data.metrics.users.active }) }}
                ·
                {{ t('adminOverview.usersAdmin', { n: data.metrics.users.admin }) }}
                <template v-if="data.metrics.users.pending">
                  ·
                  <span class="text-warning">{{ t('adminOverview.usersPending', { n: data.metrics.users.pending }) }}</span>
                </template>
              </div>
            </div>
          </el-col>
          <el-col :span="6">
            <div class="metric-card">
              <div class="metric-card__value">{{ data.metrics.images.total }}</div>
              <div class="metric-card__label">{{ t('adminOverview.images') }}</div>
              <div class="metric-card__sub">
                {{ fmtBytes(data.metrics.images.total_size) }}
                <template v-if="data.metrics.images.video">
                  · {{ t('adminOverview.imagesVideo', { n: data.metrics.images.video }) }}
                </template>
              </div>
            </div>
          </el-col>
          <el-col :span="6">
            <div class="metric-card">
              <div class="metric-card__value">{{ data.metrics.albums.total }}</div>
              <div class="metric-card__label">{{ t('adminOverview.albums') }}</div>
            </div>
          </el-col>
          <el-col :span="6">
            <div class="metric-card">
              <div class="metric-card__value">{{ data.metrics.tokens.total }}</div>
              <div class="metric-card__label">{{ t('adminOverview.tokens') }}</div>
            </div>
          </el-col>
        </el-row>
      </el-card>

      <!-- 存储概览 -->
      <el-card class="section-card">
        <template #header>
          <span class="section-title">{{ t('adminOverview.storageMetrics') }}</span>
        </template>
        <el-row :gutter="12">
          <el-col :span="12">
            <div class="metric-card">
              <div class="metric-card__value">{{ data.metrics.backends.enabled }}<span class="metric-card__unit"> / {{ data.metrics.backends.total }}</span></div>
              <div class="metric-card__label">{{ t('adminOverview.backends') }}</div>
            </div>
          </el-col>
          <el-col :span="12">
            <div class="metric-card">
              <div class="metric-card__value">{{ fmtBytes(data.metrics.images.total_size) }}</div>
              <div class="metric-card__label">{{ t('adminOverview.imageSize') }}</div>
            </div>
          </el-col>
        </el-row>
      </el-card>

      <!-- 上传趋势 -->
      <el-card class="section-card">
        <template #header>
          <span class="section-title">{{ t('adminOverview.uploadTrend') }}</span>
        </template>
        <BarChart :items="uploadTrend" :height="140" />
        <div class="trend-summary">
          {{ t('adminOverview.uploadTrendSub', { n: trend.days, count: uploadsTotal, bytes: fmtBytes(uploadsBytes) }) }}
        </div>
      </el-card>

      <!-- 转发流量 -->
      <el-card class="section-card">
        <template #header>
          <span class="section-title">{{ t('adminOverview.proxiedTrend') }}</span>
        </template>
        <BarChart :items="proxiedTrend" :height="140" />
        <div class="trend-summary">
          {{ t('adminOverview.proxiedTrendSub', { n: trend.days, bytes: fmtBytes(proxiedTotal) }) }}
          · {{ t('adminOverview.proxiedToday', { bytes: fmtBytes(proxiedToday) }) }}
        </div>
        <p class="trend-note">{{ t('adminOverview.proxiedTrendHint') }}</p>
      </el-card>

      <!-- 系统信息 -->
      <el-card class="section-card">
        <template #header>
          <span class="section-title">{{ t('adminOverview.systemInfo') }}</span>
        </template>
        <el-descriptions :column="3" border size="small">
          <el-descriptions-item :label="t('adminOverview.version')">v{{ data.system.version }}</el-descriptions-item>
          <el-descriptions-item :label="t('adminOverview.database')">{{ data.system.database }}</el-descriptions-item>
          <el-descriptions-item :label="t('adminOverview.cache')">
            <el-tag :type="data.system.cache === 'redis' ? 'success' : 'info'" size="small">
              {{ data.system.cache }}
            </el-tag>
          </el-descriptions-item>
          <el-descriptions-item :label="t('adminOverview.python')">{{ data.system.python }}</el-descriptions-item>
          <el-descriptions-item :label="t('adminOverview.scheduler')">
            <el-tag :type="data.system.scheduler === 'running' ? 'success' : data.system.scheduler === 'external' ? 'warning' : 'info'" size="small">
              {{ t(`adminOverview.scheduler_${data.system.scheduler}`) }}
            </el-tag>
          </el-descriptions-item>
        </el-descriptions>
      </el-card>
    </template>
  </div>
</template>

<style scoped>
.section-card {
  margin-bottom: 12px;
}

.section-card:last-child {
  margin-bottom: 0;
}

.section-card :deep(.el-card__header) {
  padding: 8px 12px;
}

.section-card :deep(.el-card__body) {
  padding: 8px 12px;
}

.page__header {
  margin-bottom: 12px;
}

.section-title {
  font-weight: 600;
  font-size: 14px;
}

.ip-tag {
  font-family: ui-monospace, SFMono-Regular, "SF Mono", Menlo, Consolas, monospace;
  margin-left: 10px;
  vertical-align: middle;
}

.kv-chip {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 4px 0;
}

.kv-chip__label {
  font-size: 13px;
  color: var(--el-text-color-regular);
}

.metric-card {
  text-align: center;
  padding: 8px 4px;
}

.metric-card__value {
  font-size: 24px;
  font-weight: 700;
  color: var(--el-color-primary);
  line-height: 1.3;
  word-break: break-all;
}

.metric-card__unit {
  font-size: 14px;
  font-weight: 400;
  color: var(--el-text-color-secondary);
}

.metric-card__label {
  margin-top: 2px;
  font-size: 12px;
  color: var(--el-text-color-regular);
}

.metric-card__sub {
  margin-top: 2px;
  font-size: 11px;
  color: var(--el-text-color-secondary);
}

.trend-summary {
  margin-top: 8px;
  font-size: 12px;
  color: var(--el-text-color-regular);
}

.trend-note {
  margin: 4px 0 0;
  font-size: 11px;
  color: var(--el-text-color-secondary);
}

.text-warning {
  color: var(--el-color-warning);
}
</style>