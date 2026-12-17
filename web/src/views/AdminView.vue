<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'

import { api, errorMessage } from '@/api/client'
import HookSlot from '@/components/hook/HookSlot.vue'
import { t, locale } from '@/i18n'
import { useSiteStore } from '@/stores/site'
import { bytesToGb, gbToBytes } from '@/utils/format'

const site = useSiteStore()

//: label 宽度按最长标签定，中文「审核拦截时即删除」、英文「Purge on moderation
//: block」都不折行；演示账号区域默认收起，需要配置时再展开。
const labelWidth = computed(() => (locale.value === 'en' ? '220px' : '140px'))
const demoOpen = ref([])

//: 先给 smtp 一个空壳，加载失败时表单绑定也不会炸。
const form = ref({
  smtp: { host: '', port: 25, user: '', password: '', from: '', tls: false },
  upload_fetch_proxy_labels: [],
})
const loading = ref(false)
const editable = ref([])
const TABS = ['site', 'upload', 'security', 'system', 'mail']
const tabFromHash = () => {
  const name = window.location.hash.slice(1)
  return TABS.includes(name) ? name : 'site'
}
const tab = ref(tabFromHash())
const saving = ref(false)
const testMailTo = ref('')
const testingMail = ref(false)

//: 标签分流在表单里按行编辑，提交时折回后台要求的 { tag: backend_id } 对象。
const labelBackendRows = ref([])
const backendOptions = ref([])
const labelOptions = ref([])

//: 与后端 DEFAULT_LABEL 一致：保留标签代表无标签（新注册）用户，始终可选。
const DEFAULT_LABEL = 'default'

function syncLabelBackendRows() {
  const map = form.value.label_backend_map || {}
  labelBackendRows.value = Object.entries(map).map(([tag, backend]) => ({
    tag,
    backend: Number(backend) || '',
  }))
}

function labelBackendMap() {
  const map = {}
  labelBackendRows.value.forEach((row) => {
    const tag = String(row.tag || '').trim().toLowerCase()
    if (tag && row.backend) map[tag] = Number(row.backend)
  })
  return map
}

function addLabelBackendRow() {
  labelBackendRows.value.push({ tag: '', backend: '' })
}

function removeLabelBackendRow(index) {
  labelBackendRows.value.splice(index, 1)
}

//: 按标签封顶同样按行编辑，提交时折回后台要求的 { tag: { bytes, count } } 对象；
//: 任一维度留空即视为不限（提交时转 null），两维都空等于删掉这条规则。
const labelQuotaRows = ref([])

function syncLabelQuotaRows() {
  const map = form.value.label_upload_quota_map || {}
  labelQuotaRows.value = Object.entries(map).map(([tag, spec]) => ({
    tag,
    bytes: bytesToGb(spec && spec.bytes),
    count: spec && spec.count ? String(spec.count) : '',
  }))
}

function labelQuotaMap() {
  const map = {}
  labelQuotaRows.value.forEach((row) => {
    const tag = String(row.tag || '').trim().toLowerCase()
    if (!tag) return
    const bytes = String(row.bytes || '').trim()
    const count = String(row.count || '').trim()
    const spec = {
      bytes: gbToBytes(bytes),
      count: count === '' ? null : Number(count),
    }
    if (spec.bytes === null && spec.count === null) return
    map[tag] = spec
  })
  return map
}

function addLabelQuotaRow() {
  labelQuotaRows.value.push({ tag: '', bytes: '', count: '' })
}

function removeLabelQuotaRow(index) {
  labelQuotaRows.value.splice(index, 1)
}

//: 选项指向后端实例，显示实例名称；同一驱动能建多个实例，驱动标题无法区分。
function backendLabel(item) {
  return item.name + (item.enabled ? '' : ` (${t('adminSite.labelBackendDisabled')})`)
}

async function loadLabelBackendOptions() {
  try {
    const [backends, users] = await Promise.all([
      api.get('/backends'),
      api.get('/users', { query: { limit: 1 } }),
    ])
    backendOptions.value = backends?.items || []
    labelOptions.value = [...new Set([DEFAULT_LABEL, ...(users?.labels || [])])]
  } catch (error) {
    ElMessage.error(errorMessage(error, t('adminSite.loadFailed')))
  }
}

//: 后端按秒存，界面按天填；清图默认每月一次。
const purgeIntervalDays = computed({
  get: () => Math.round((form.value.demo_purge_interval || 2592000) / 86400),
  set: (value) => {
    form.value.demo_purge_interval = Math.max(1, Number(value) || 1) * 86400
  },
})

async function loadSettings() {
  loading.value = true
  try {
    const data = await api.get('/settings')
    form.value = data?.items || {}
    if (!Array.isArray(form.value.upload_fetch_proxy_labels)) {
      form.value.upload_fetch_proxy_labels = []
    }
    editable.value = data?.editable || []
    syncLabelBackendRows()
    syncLabelQuotaRows()
  } catch (error) {
    ElMessage.error(errorMessage(error, t('adminSite.loadFailed')))
  } finally {
    loading.value = false
  }
}

async function saveSettings() {
  const payload = {}
  editable.value.forEach((key) => {
    payload[key] = form.value[key]
  })
  if (editable.value.includes('label_backend_map')) {
    payload.label_backend_map = labelBackendMap()
  }
  if (editable.value.includes('label_upload_quota_map')) {
    payload.label_upload_quota_map = labelQuotaMap()
  }
  saving.value = true
  try {
    const data = await api.put('/settings', { json: payload })
    form.value = data?.items || form.value
    syncLabelBackendRows()
    syncLabelQuotaRows()
    await site.load()
    ElMessage.success(t('adminSite.saved'))
  } catch (error) {
    ElMessage.error(errorMessage(error, t('adminSite.saveFailed')))
  } finally {
    saving.value = false
  }
}

//: 测试邮件走服务端已保存的配置，改完要先生效再测。
async function sendTestMail() {
  testingMail.value = true
  try {
    const data = await api.post('/settings/smtp/test', {
      json: { to: testMailTo.value.trim() || undefined },
    })
    ElMessage.success(t('adminSite.testSent', { to: data?.to || '' }))
  } catch (error) {
    ElMessage.error(
      t('adminSite.testFailed', { message: errorMessage(error, t('common.unknown')) }),
    )
  } finally {
    testingMail.value = false
  }
}

function onHashChange() {
  const name = tabFromHash()
  if (name !== tab.value) tab.value = name
}

watch(tab, (name) => {
  if (window.location.hash.slice(1) !== name) {
    window.location.hash = name
  }
})

onMounted(() => {
  loadSettings()
  loadLabelBackendOptions()
  window.addEventListener('hashchange', onHashChange)
})
onUnmounted(() => window.removeEventListener('hashchange', onHashChange))
</script>

<template>
  <div v-loading="loading" class="page">
    <div class="page__header">
      <h2 class="page__title">{{ t('adminSite.title') }}</h2>
      <el-button @click="loadSettings">{{ t('common.refresh') }}</el-button>
    </div>

    <el-card>
      <template #header>
        <div class="card-header">
          <span>{{ t('adminSite.title') }}</span>
          <el-button type="primary" size="small" :loading="saving" @click="saveSettings">
            {{ t('common.save') }}
          </el-button>
        </div>
      </template>

      <el-tabs v-model="tab">
        <el-tab-pane :label="t('adminSite.tabSite')" name="site">
          <el-form :label-width="labelWidth">
            <el-form-item :label="t('adminSite.siteName')">
              <el-input v-model="form.site_name" maxlength="64" />
            </el-form-item>
            <el-form-item :label="t('adminSite.siteKeywords')">
              <el-input
                v-model="form.site_keywords"
                :placeholder="t('adminSite.siteKeywordsPlaceholder')"
              />
            </el-form-item>
            <el-form-item :label="t('adminSite.siteDescription')">
              <el-input v-model="form.site_description" type="textarea" :rows="2" />
            </el-form-item>
            <el-form-item :label="t('adminSite.loginNotice')">
              <el-input
                v-model="form.login_notice"
                :placeholder="t('adminSite.loginNoticePlaceholder')"
                maxlength="64"
              />
            </el-form-item>
            <el-form-item :label="t('adminSite.logoUrl')">
              <el-input v-model="form.site_logo" :placeholder="t('adminSite.logoPlaceholder')" />
            </el-form-item>
            <el-form-item :label="t('adminSite.background')">
              <el-input
                v-model="form.site_background"
                :placeholder="t('adminSite.backgroundPlaceholder')"
              />
            </el-form-item>
            <el-form-item :label="t('adminSite.backgroundMobile')">
              <el-input
                v-model="form.site_background_mobile"
                :placeholder="t('adminSite.backgroundMobilePlaceholder')"
              />
            </el-form-item>
            <el-form-item :label="t('adminSite.backgroundOpacity')">
              <el-slider
                v-model="form.site_background_opacity"
                :min="0"
                :max="1"
                :step="0.1"
                show-input
              />
            </el-form-item>
            <el-form-item :label="t('adminSite.icp')">
              <el-input v-model="form.site_icp" :placeholder="t('adminSite.icpPlaceholder')" />
            </el-form-item>
            <el-form-item :label="t('adminSite.footer')">
              <el-input v-model="form.site_footer" placeholder="SaintIC. All rights reserved." />
            </el-form-item>
            <el-form-item :label="t('adminSite.announcement')">
              <el-input
                v-model="form.site_announcement"
                type="textarea"
                :rows="3"
                :placeholder="t('adminSite.announcementPlaceholder')"
              />
              <span class="form-suffix">{{ t('adminSite.announcementHint') }}</span>
            </el-form-item>
          </el-form>
        </el-tab-pane>

        <el-tab-pane :label="t('adminSite.tabUpload')" name="upload">
          <el-form :label-width="labelWidth">
            <el-form-item :label="t('adminSite.uploadEnabled')">
              <el-switch v-model="form.upload_enabled" />
              <span class="form-suffix">{{ t('adminSite.uploadEnabledHint') }}</span>
            </el-form-item>
            <el-form-item :label="t('adminSite.anonymousUpload')">
              <el-switch v-model="form.allow_anonymous_upload" />
            </el-form-item>
            <el-form-item :label="t('adminSite.uploadNotice')">
              <el-input
                v-model="form.upload_notice"
                type="textarea"
                :rows="2"
                :placeholder="t('adminSite.uploadNoticePlaceholder')"
              />
            </el-form-item>
            <el-form-item :label="t('adminSite.allowedExt')">
              <el-input
                v-model="form.upload_allowed_ext"
                placeholder="jpg,jpeg,png,gif,webp,bmp,ico,heic,heif,avif,mp4,webm,mov"
              />
            </el-form-item>
            <el-form-item :label="t('adminSite.filenameMode')">
              <el-select v-model="form.upload_filename_mode" style="width: 250px">
                <el-option value="original" :label="t('adminSite.filenameModeOriginal')" />
                <el-option value="hash" :label="t('adminSite.filenameModeHash')" />
                <el-option value="timestamp" :label="t('adminSite.filenameModeTimestamp')" />
              </el-select>
              <span class="form-suffix">{{ t('adminSite.filenameModeHint') }}</span>
            </el-form-item>
            <el-form-item :label="t('adminSite.imageMaxSize')">
              <el-input-number
                v-model="form.upload_image_max_size"
                :min="1"
                :max="1024"
              />
              <span class="form-suffix">{{ t('adminSite.imageMaxSizeUnit') }}</span>
            </el-form-item>
            <el-form-item :label="t('adminSite.videoMaxSize')">
              <el-input-number
                v-model="form.upload_video_max_size"
                :min="1"
                :max="1024"
              />
              <span class="form-suffix">{{ t('adminSite.videoMaxSizeUnit') }}</span>
            </el-form-item>
            <el-form-item :label="t('adminSite.uploadCountLimit')">
              <el-input-number v-model="form.upload_count_limit" :min="1" :max="100" />
              <span class="form-suffix">{{ t('adminSite.uploadCountLimitUnit') }}</span>
            </el-form-item>
            <el-form-item :label="t('adminSite.allowVideo')">
              <el-switch v-model="form.allow_video" />
            </el-form-item>
            <el-form-item :label="t('adminSite.expireDefault')">
              <el-input-number
                v-model="form.image_expire_default_days"
                :min="0"
                :max="3650"
              />
              <span class="form-suffix">{{ t('adminSite.expireDefaultUnit') }}</span>
            </el-form-item>
            <el-form-item :label="t('adminSite.expireMax')">
              <el-input-number v-model="form.image_expire_max_days" :min="0" :max="3650" />
              <span class="form-suffix">{{ t('adminSite.expireMaxUnit') }}</span>
            </el-form-item>
            <el-form-item :label="t('adminSite.uploadBackend')">
              <el-radio-group v-model="form.upload_backend_id">
                <el-radio
                  v-for="item in backendOptions"
                  :key="item.id"
                  :value="item.id"
                >
                  {{ backendLabel(item) }}
                </el-radio>
              </el-radio-group>
              <span class="form-suffix">{{ t('adminSite.uploadBackendHint') }}</span>
            </el-form-item>
            <el-form-item :label="t('adminSite.labelBackend')">
              <div style="width: 100%">
                <div
                  v-for="(row, index) in labelBackendRows"
                  :key="index"
                  style="display: flex; gap: 8px; align-items: center; margin-bottom: 8px"
                >
                  <el-select
                    v-model="row.tag"
                    filterable
                    allow-create
                    default-first-option
                    :placeholder="t('adminSite.labelBackendTagPlaceholder')"
                    style="flex: 1"
                  >
                    <el-option
                      v-for="label in labelOptions"
                      :key="label"
                      :value="label"
                      :label="label"
                    />
                  </el-select>
                  <el-select
                    v-model="row.backend"
                    :placeholder="t('adminSite.labelBackendTargetPlaceholder')"
                    style="flex: 1"
                  >
                    <el-option
                      v-for="item in backendOptions"
                      :key="item.id"
                      :value="item.id"
                      :label="backendLabel(item)"
                    />
                  </el-select>
                  <el-button @click="removeLabelBackendRow(index)">
                    {{ t('common.remove') }}
                  </el-button>
                </div>
                <div v-if="!labelBackendRows.length" class="form-suffix">
                  {{ t('adminSite.labelBackendEmpty') }}
                </div>
                <el-button @click="addLabelBackendRow">
                  {{ t('adminSite.labelBackendAdd') }}
                </el-button>
                <span class="form-suffix">{{ t('adminSite.labelBackendHint') }}</span>
              </div>
            </el-form-item>
            <el-form-item :label="t('adminSite.labelUploadQuota')">
              <div style="width: 100%">
                <div
                  v-for="(row, index) in labelQuotaRows"
                  :key="index"
                  style="display: flex; gap: 8px; align-items: center; margin-bottom: 8px"
                >
                  <el-select
                    v-model="row.tag"
                    filterable
                    allow-create
                    default-first-option
                    :placeholder="t('adminSite.labelBackendTagPlaceholder')"
                    style="flex: 1.2"
                  >
                    <el-option
                      v-for="label in labelOptions"
                      :key="label"
                      :value="label"
                      :label="label"
                    />
                  </el-select>
                  <el-input
                    v-model="row.bytes"
                    type="number"
                    min="0"
                    step="any"
                    :placeholder="t('adminSite.labelQuotaBytesPlaceholder')"
                    style="flex: 1"
                  />
                  <el-input
                    v-model="row.count"
                    type="number"
                    min="1"
                    :placeholder="t('adminSite.labelQuotaCountPlaceholder')"
                    style="flex: 1"
                  />
                  <el-button @click="removeLabelQuotaRow(index)">
                    {{ t('common.remove') }}
                  </el-button>
                </div>
                <div v-if="!labelQuotaRows.length" class="form-suffix">
                  {{ t('adminSite.labelQuotaEmpty') }}
                </div>
                <el-button @click="addLabelQuotaRow">
                  {{ t('adminSite.labelQuotaAdd') }}
                </el-button>
                <span class="form-suffix">{{ t('adminSite.labelQuotaHint') }}</span>
              </div>
            </el-form-item>
            <el-form-item :label="t('adminSite.linkMode')">
              <el-select v-model="form.link_mode" style="width: 170px">
                <el-option value="raw-proxy" :label="t('adminSite.linkModeRawProxy')" />
                <el-option value="raw-jump" :label="t('adminSite.linkModeRawJump')" />
                <el-option value="direct" :label="t('adminSite.linkModeDirect')" />
              </el-select>
              <span class="form-suffix">{{ t('adminSite.linkModeHint') }}</span>
            </el-form-item>
            <el-form-item :label="t('adminSite.fetchProxy')">
              <el-input
                v-model="form.upload_fetch_proxy"
                :placeholder="t('adminSite.fetchProxyPlaceholder')"
              />
              <span class="form-suffix">{{ t('adminSite.fetchProxyHint') }}</span>
            </el-form-item>
            <el-form-item :label="t('adminSite.fetchProxyLabels')">
              <el-select
                v-model="form.upload_fetch_proxy_labels"
                multiple
                filterable
                allow-create
                default-first-option
                :placeholder="t('adminSite.fetchProxyLabelsPlaceholder')"
                style="width: 100%"
              >
                <el-option
                  v-for="label in labelOptions"
                  :key="label"
                  :value="label"
                  :label="label"
                />
              </el-select>
              <span class="form-suffix">{{ t('adminSite.fetchProxyLabelsHint') }}</span>
            </el-form-item>
          </el-form>
        </el-tab-pane>

        <el-tab-pane :label="t('adminSite.tabSecurity')" name="security">
          <el-form :label-width="labelWidth">
            <el-form-item :label="t('adminSite.apiRateLimit')">
              <el-input-number v-model="form.api_rate_limit" :min="0" :max="6000" />
              <span class="form-suffix">{{ t('adminSite.apiRateLimitHint') }}</span>
            </el-form-item>
            <el-form-item :label="t('adminSite.rawRateLimit')">
              <el-input-number v-model="form.raw_rate_limit" :min="0" :max="60000" />
              <span class="form-suffix">{{ t('adminSite.rawRateLimitHint') }}</span>
            </el-form-item>
            <el-form-item :label="t('adminSite.hotlinkAllowEmpty')">
              <el-switch v-model="form.hotlink_allow_empty" />
              <span class="form-suffix">{{ t('adminSite.hotlinkAllowEmptyHint') }}</span>
            </el-form-item>
            <el-divider />
            <el-form-item :label="t('adminSite.ipAccessMode')">
              <el-select v-model="form.ip_access_mode" style="width: 220px">
                <el-option value="off" :label="t('adminSite.ipAccessModeOff')" />
                <el-option value="allow" :label="t('adminSite.ipAccessModeAllow')" />
                <el-option value="deny" :label="t('adminSite.ipAccessModeDeny')" />
              </el-select>
              <span class="form-suffix">{{ t('adminSite.ipAccessModeHint') }}</span>
            </el-form-item>
            <el-form-item
              v-if="form.ip_access_mode && form.ip_access_mode !== 'off'"
              :label="t('adminSite.ipAccessList')"
            >
              <el-input
                v-model="form.ip_access_list"
                type="textarea"
                :rows="3"
                :placeholder="t('adminSite.ipAccessListPlaceholder')"
              />
              <span class="form-suffix">{{ t('adminSite.ipAccessListHint') }}</span>
            </el-form-item>
            <el-divider />
            <el-form-item :label="t('adminSite.uaControlEnabled')">
              <el-switch v-model="form.ua_control_enabled" />
              <span class="form-suffix">{{ t('adminSite.uaControlEnabledHint') }}</span>
            </el-form-item>
            <el-form-item :label="t('adminSite.uaAllowEmpty')">
              <el-switch v-model="form.ua_allow_empty" />
              <span class="form-suffix">{{ t('adminSite.uaAllowEmptyHint') }}</span>
            </el-form-item>
            <el-form-item :label="t('adminSite.uaBlockKeywords')">
              <el-input
                v-model="form.ua_block_keywords"
                :placeholder="t('adminSite.uaBlockKeywordsPlaceholder')"
              />
              <span class="form-suffix">{{ t('adminSite.uaBlockKeywordsHint') }}</span>
            </el-form-item>
          </el-form>
        </el-tab-pane>

        <el-tab-pane :label="t('adminSite.tabSystem')" name="system">
          <el-form :label-width="labelWidth">
            <el-form-item :label="t('adminSite.plaza')">
              <el-switch v-model="form.plaza_enabled" />
              <span class="form-suffix">{{ t('adminSite.plazaHint') }}</span>
            </el-form-item>
            <el-form-item :label="t('adminSite.allowRegister')">
              <el-switch v-model="form.allow_register" />
            </el-form-item>
            <el-form-item :label="t('adminSite.registerReview')">
              <el-switch v-model="form.register_review" />
              <span class="form-suffix">{{ t('adminSite.registerReviewHint') }}</span>
            </el-form-item>
            <el-form-item :label="t('adminSite.reviewAutoPurge')">
              <el-switch v-model="form.review_auto_purge" />
              <span class="form-suffix">{{ t('adminSite.reviewAutoPurgeHint') }}</span>
            </el-form-item>
            <el-form-item :label="t('adminSite.forbiddenUsername')">
              <el-input
                v-model="form.forbidden_username"
                :placeholder="t('adminSite.forbiddenUsernamePlaceholder')"
              />
            </el-form-item>
            <el-form-item :label="t('adminSite.passwordLogin')">
              <el-switch v-model="form.password_login" />
              <span class="form-suffix">{{ t('adminSite.passwordLoginHint') }}</span>
            </el-form-item>
            <!--: 演示账号是低频配置，手风琴默认收起，不让它把系统页撑长。 -->
            <el-collapse v-model="demoOpen" class="demo-collapse">
              <el-collapse-item :title="t('adminSite.demoTitle')" name="demo">
                <el-form-item :label="t('adminSite.demoEnabled')">
                  <el-switch v-model="form.demo_rotate_enabled" />
                  <span class="form-suffix">{{ t('adminSite.demoEnabledHint') }}</span>
                </el-form-item>
                <el-form-item :label="t('adminSite.demoUsername')">
                  <el-input
                    v-model="form.demo_rotate_username"
                    :placeholder="t('adminSite.demoUsernamePlaceholder')"
                  />
                </el-form-item>
                <el-form-item :label="t('adminSite.demoPassword')">
                  <el-input
                    v-model="form.demo_rotate_password"
                    type="password"
                    show-password
                    :placeholder="t('adminSite.demoPasswordPlaceholder')"
                  />
                </el-form-item>
                <el-form-item :label="t('adminSite.demoInterval')">
                  <el-input-number
                    v-model="form.demo_rotate_interval"
                    :min="60"
                    :max="86400"
                    :step="60"
                  />
                  <span class="form-suffix">{{ t('adminSite.demoIntervalHint') }}</span>
                </el-form-item>
                <el-form-item :label="t('adminSite.demoPurgeEnabled')">
                  <el-switch v-model="form.demo_purge_enabled" />
                  <span class="form-suffix">{{ t('adminSite.demoPurgeEnabledHint') }}</span>
                </el-form-item>
                <el-form-item :label="t('adminSite.demoPurgeInterval')">
                  <el-input-number
                    v-model="purgeIntervalDays"
                    :min="1"
                    :max="365"
                    :step="1"
                  />
                  <span class="form-suffix">{{ t('adminSite.demoPurgeIntervalHint') }}</span>
                </el-form-item>
              </el-collapse-item>
            </el-collapse>
          </el-form>
        </el-tab-pane>

        <el-tab-pane :label="t('adminSite.tabMail')" name="mail">
          <el-alert
            type="info"
            :closable="false"
            show-icon
            style="margin-bottom: 16px"
            :title="t('adminSite.mailAlertTitle')"
            :description="t('adminSite.mailAlertDesc')"
          />
          <el-form :label-width="labelWidth">
            <el-form-item :label="t('adminSite.smtpHost')">
              <el-input
                v-model="form.smtp.host"
                :placeholder="t('adminSite.smtpHostPlaceholder')"
              />
            </el-form-item>
            <el-form-item :label="t('adminSite.port')">
              <el-input-number v-model="form.smtp.port" :min="1" :max="65535" />
              <span class="form-suffix">{{ t('adminSite.portHint') }}</span>
            </el-form-item>
            <el-form-item label="STARTTLS">
              <el-switch v-model="form.smtp.tls" />
              <span class="form-suffix">{{ t('adminSite.starttlsHint') }}</span>
            </el-form-item>
            <el-form-item :label="t('adminSite.smtpUser')">
              <el-input
                v-model="form.smtp.user"
                :placeholder="t('adminSite.smtpAuthPlaceholder')"
              />
            </el-form-item>
            <el-form-item :label="t('adminSite.smtpPassword')">
              <el-input
                v-model="form.smtp.password"
                type="password"
                show-password
                :placeholder="t('adminSite.smtpAuthPlaceholder')"
              />
              <span class="form-suffix">{{ t('adminSite.smtpPasswordHint') }}</span>
            </el-form-item>
            <el-form-item :label="t('adminSite.smtpFrom')">
              <el-input v-model="form.smtp.from" placeholder="sapic@example.com" />
            </el-form-item>
            <el-form-item :label="t('adminSite.testRecipient')">
              <el-input
                v-model="testMailTo"
                :placeholder="t('adminSite.testRecipientPlaceholder')"
              />
            </el-form-item>
            <el-form-item>
              <el-button :loading="testingMail" @click="sendTestMail">
                {{ t('adminSite.sendTest') }}
              </el-button>
              <span class="form-suffix">{{ t('adminSite.testHint') }}</span>
            </el-form-item>
          </el-form>
        </el-tab-pane>
      </el-tabs>
    </el-card>

    <HookSlot slot="admin.site_setting" show-title style="margin-top: 16px" />
  </div>
</template>
