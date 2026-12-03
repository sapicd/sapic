<script setup>
import { onMounted, ref } from 'vue'

import { api, errorMessage } from '@/api/client'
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
          <el-col :span="6">
            <div class="metric-card">
              <div class="metric-card__value">{{ data.metrics.backends.enabled }}<span class="metric-card__unit"> / {{ data.metrics.backends.total }}</span></div>
              <div class="metric-card__label">{{ t('adminOverview.backends') }}</div>
            </div>
          </el-col>
          <el-col :span="6">
            <div class="metric-card">
              <div class="metric-card__value">{{ data.metrics.replicas.total }}</div>
              <div class="metric-card__label">{{ t('adminOverview.replicas') }}</div>
            </div>
          </el-col>
          <el-col :span="6">
            <div class="metric-card">
              <div class="metric-card__value">{{ fmtBytes(data.metrics.replicas.storage_used) }}</div>
              <div class="metric-card__label">{{ t('adminOverview.storageUsed') }}</div>
            </div>
          </el-col>
          <el-col :span="6">
            <div class="metric-card">
              <div class="metric-card__value">{{ fmtBytes(data.metrics.images.total_size) }}</div>
              <div class="metric-card__label">{{ t('adminOverview.imageSize') }}</div>
            </div>
          </el-col>
        </el-row>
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

.text-warning {
  color: var(--el-color-warning);
}
</style>