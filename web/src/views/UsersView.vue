<script setup>
import { computed, onMounted, ref } from 'vue'

import { api, errorMessage } from '@/api/client'
import { t } from '@/i18n'
import { useSessionStore } from '@/stores/session'
import { bytesToGb, formatSize, formatTime, gbToBytes } from '@/utils/format'

//: 状态与筛选项都随语言切换，所以用 computed 而不是模块级常量。
const STATUS_META = computed(() => ({
  '-2': { label: t('users.statusRejected'), type: 'info' },
  '-1': { label: t('users.statusPending'), type: 'warning' },
  0: { label: t('users.statusDisabled'), type: 'danger' },
  1: { label: t('users.statusActive'), type: 'success' },
}))

const STATUS_FILTERS = computed(() => [
  { label: t('users.allStatuses'), value: '' },
  { label: t('users.statusActive'), value: 1 },
  { label: t('users.statusPending'), value: -1 },
  { label: t('users.statusDisabled'), value: 0 },
  { label: t('users.statusRejected'), value: -2 },
])

//: 空标签与 default 都视为未分组，列表里不展示。
const DEFAULT_LABEL = 'default'
const displayLabels = (row) => (row.labels || []).filter(label => label !== DEFAULT_LABEL)

const session = useSessionStore()

//: 每页数量选项：默认 15 位用户，页码器上可切换。
const PAGE_SIZE_OPTIONS = [15, 30, 60, 90]

const keyword = ref('')
const statusFilter = ref('')
const labelFilter = ref('')
const labels = ref([])
const users = ref([])
const counts = ref({ total: 0, pending: 0 })
const page = ref(1)
const pageSize = ref(15)
const total = ref(0)
const loading = ref(false)
const selected = ref([])

//: 标签弹窗：单个用户打开时预填现有标签并用覆盖模式，批量默认追加。
const labelDialog = ref(false)
const labelTargets = ref([])
const labelMode = ref('add')
const labelDraft = ref([])
const labelSaving = ref(false)

//: 上传封顶弹窗：单用户打开时预填当前值；批量设置同一上限，留空表示不限。
const quotaDialog = ref(false)
const quotaTargets = ref([])
const quotaBytes = ref('')
const quotaCount = ref('')
const quotaSaving = ref(false)

const pendingHint = computed(() => counts.value.pending > 0 && counts.value.pending)

//: 批量操作按选中用户的类型决定显示哪些按钮。
const hasPending = computed(() => selected.value.some(u => u.status === -1))
const hasActive = computed(() => selected.value.some(u => u.status === 1))
const hasInactive = computed(() => selected.value.some(u => u.status === 0 || u.status === -2))
const hasNonAdmin = computed(() => selected.value.some(u => !u.is_admin))
const hasAdmin = computed(() => selected.value.some(u => u.is_admin))

function metaOf(status) {
  return STATUS_META.value[String(status)] || { label: t('common.unknown'), type: 'info' }
}

function isSelf(user) {
  return user.id === session.user?.id
}

//: 请求序号：快速翻页或改每页数量时，后发的请求可能先回来，旧响应要丢弃。
let requestSeq = 0

async function loadUsers(target = page.value) {
  const seq = ++requestSeq
  loading.value = true
  try {
    const data = await api.get('/users', {
      query: {
        keyword: keyword.value,
        status: statusFilter.value,
        label: labelFilter.value,
        page: target,
        page_size: pageSize.value,
      },
    })
    if (seq !== requestSeq) return
    users.value = data?.items || []
    total.value = Number(data?.total || 0)
    page.value = Number(data?.page || target)
    counts.value = data?.counts || counts.value
    labels.value = data?.labels || labels.value
    //: 表格不保留跨页选中，换数据后同步清空本地选中集合。
    selected.value = []
  } catch (error) {
    if (seq !== requestSeq) return
    ElMessage.error(errorMessage(error, t('users.loadFailed')))
  } finally {
    if (seq === requestSeq) loading.value = false
  }
}

//: 重拉当前页；删空后自动退回上一页，避免停在空白页上。
async function reload() {
  await loadUsers(page.value)
  if (!users.value.length && page.value > 1) await loadUsers(page.value - 1)
}

function changePage(target) {
  loadUsers(target)
}

//: 每页数量变了，原先的页码没有意义，统一回到第 1 页。
function changeSize(size) {
  pageSize.value = Number(size) || pageSize.value
  loadUsers(1)
}

async function refreshCounts() {
  try {
    const data = await api.get('/users', { query: { limit: 1 } })
    counts.value = data?.counts || counts.value
  } catch (error) {
    //: 计数只是辅助信息，刷新失败不打扰用户。
  }
}

//: 拒绝理由会写进通知邮件，所以先收集再提交，而不是一键拒绝。
const rejectDialog = ref(false)
const rejectReason = ref('')
const rejecting = ref([])

async function confirmReject() {
  if (!rejecting.value.length) return
  let success = 0
  for (const user of rejecting.value) {
    try {
      await api.patch(`/users/${user.id}`, {
        json: { status: -2, reason: rejectReason.value.trim() },
      })
      Object.assign(user, { status: -2, status_reason: rejectReason.value.trim() })
      success++
    } catch (e) {
      //: 单个失败跳过，继续处理其余用户。
    }
  }
  rejectDialog.value = false
  if (success) {
    refreshCounts()
    ElMessage.success(t('users.batchRejected', { n: success }))
  }
}

//: ---------- 批量操作 ----------

async function _batchPatch(filterFn, payload, okMsg) {
  const targets = selected.value.filter(filterFn)
  if (!targets.length) return
  let success = 0
  for (const user of targets) {
    try {
      const data = await api.patch(`/users/${user.id}`, { json: payload })
      Object.assign(user, data?.user || {})
      success++
    } catch (e) {
      //: 单个失败跳过，继续处理其余。
    }
  }
  if (success) {
    if ('status' in payload) refreshCounts()
    ElMessage.success(okMsg.replace('{n}', String(success)))
  }
}

function batchApprove() {
  _batchPatch(
    u => u.status === -1 && !isSelf(u),
    { status: 1 },
    t('users.batchApproved'),
  )
}

function batchReject() {
  const targets = selected.value.filter(u => u.status === -1 && !isSelf(u))
  if (!targets.length) return
  rejecting.value = targets
  rejectReason.value = ''
  rejectDialog.value = true
}

function batchDisable() {
  _batchPatch(
    u => u.status === 1 && !isSelf(u),
    { status: 0 },
    t('users.batchDisabled'),
  )
}

function batchEnable() {
  _batchPatch(
    u => u.status !== 1 && u.status !== -1 && !isSelf(u),
    { status: 1 },
    t('users.batchEnabled'),
  )
}

function batchGrantAdmin() {
  _batchPatch(
    u => !u.is_admin && !isSelf(u),
    { is_admin: true },
    t('users.batchAdminGranted'),
  )
}

async function batchRevokeAdmin() {
  const targets = selected.value.filter(u => u.is_admin && !isSelf(u))
  if (!targets.length) return
  try {
    await ElMessageBox.confirm(
      t('users.batchAdminRevokeConfirm', { n: targets.length }),
      t('users.batchAdminRevokeTitle'),
      { type: 'warning' },
    )
  } catch (e) {
    return
  }
  await _batchPatch(
    u => u.is_admin && !isSelf(u),
    { is_admin: false },
    t('users.batchAdminRevoked'),
  )
}

async function batchRemove() {
  const targets = selected.value.filter(u => !isSelf(u))
  if (!targets.length) return
  try {
    await ElMessageBox.confirm(
      t('users.batchDeleteConfirm', { n: targets.length }),
      t('users.batchDeleteTitle'),
      { type: 'warning', confirmButtonText: t('common.delete') },
    )
  } catch (e) {
    return
  }
  let success = 0
  for (const user of targets) {
    try {
      await api.del(`/users/${user.id}`)
      success++
    } catch (e) {
      //: 单个失败跳过。
    }
  }
  if (success) {
    await reload()
    ElMessage.success(t('users.batchDeleted', { n: success }))
  }
}

function onBatchCommand(command) {
  const actions = {
    labels: () => openLabels(selected.value),
    quota: () => openQuota(selected.value),
    approve: batchApprove,
    reject: batchReject,
    disable: batchDisable,
    enable: batchEnable,
    grantAdmin: batchGrantAdmin,
    revokeAdmin: batchRevokeAdmin,
    remove: batchRemove,
  }
  actions[command]?.()
}

function onSelectionChange(rows) {
  selected.value = rows
}

function openLabels(rows) {
  if (!rows.length) return
  labelTargets.value = rows
  labelMode.value = rows.length === 1 ? 'replace' : 'add'
  labelDraft.value = rows.length === 1 ? [...(rows[0].labels || [])] : []
  labelDialog.value = true
}

async function confirmLabels() {
  const ids = labelTargets.value.map((row) => row.id)
  if (!ids.length) return
  if (labelMode.value === 'remove' && !labelDraft.value.length) {
    ElMessage.warning(t('users.labelRemoveRequired'))
    return
  }
  labelSaving.value = true
  try {
    await api.post('/users/labels', {
      json: { ids, mode: labelMode.value, labels: labelDraft.value },
    })
    labelDialog.value = false
    await reload()
    ElMessage.success(t('users.labelSaved'))
  } catch (error) {
    ElMessage.error(errorMessage(error, t('users.labelSaveFailed')))
  } finally {
    labelSaving.value = false
  }
}

function openQuota(rows) {
  if (!rows.length) return
  quotaTargets.value = rows
  //: 单个用户预填当前值；批量打开时留空，由管理员统一填写。
  quotaBytes.value = rows.length === 1
    ? String(bytesToGb(rows[0].upload_quota_bytes))
    : ''
  quotaCount.value = rows.length === 1 && rows[0].upload_quota_count
    ? String(rows[0].upload_quota_count)
    : ''
  quotaDialog.value = true
}

async function confirmQuota() {
  const ids = quotaTargets.value.map((row) => row.id)
  if (!ids.length) return
  const bytes = String(quotaBytes.value).trim()
  const count = String(quotaCount.value).trim()
  const payload = {
    upload_quota_bytes: gbToBytes(bytes),
    upload_quota_count: count === '' ? null : Number(count),
  }
  quotaSaving.value = true
  let success = 0
  for (const user of quotaTargets.value) {
    try {
      const data = await api.patch(`/users/${user.id}`, { json: payload })
      Object.assign(user, data?.user || {})
      success++
    } catch (error) {
      ElMessage.error(errorMessage(error, t('users.quotaSaveFailed')))
    }
  }
  quotaDialog.value = false
  quotaSaving.value = false
  if (success) {
    ElMessage.success(t('users.quotaSaved', { n: success }))
  }
}

//: 表格里的封顶摘要：字节用可读大小，张数带单位，未设显示 -。
function quotaText(row) {
  const bytes = row.upload_quota_bytes
  const count = row.upload_quota_count
  if (!bytes && !count) return '-'
  const parts = []
  if (bytes) parts.push(formatSize(bytes))
  if (count) parts.push(t('users.quotaCountUnit', { n: count }))
  return parts.join(' / ')
}

function search() {
  return loadUsers(1)
}

onMounted(() => loadUsers(1))
</script>

<template>
  <div class="page">
    <div class="page__header">
      <h2 class="page__title">{{ t('users.title') }}</h2>
      <el-button @click="reload">{{ t('common.refresh') }}</el-button>
    </div>

    <el-card>
      <template #header>
        <div class="card-header">
          <span>
            {{ t('users.totalUsers', { n: counts.total }) }}
            <el-tag v-if="pendingHint" type="warning" size="small" effect="plain">
              {{ t('users.pendingHint', { n: pendingHint }) }}
            </el-tag>
          </span>
          <div class="user-toolbar">
            <el-select
              v-model="statusFilter"
              size="small"
              style="width: 120px"
              @change="search"
            >
              <el-option
                v-for="option in STATUS_FILTERS"
                :key="String(option.value)"
                :label="option.label"
                :value="option.value"
              />
            </el-select>
            <el-select
              v-model="labelFilter"
              size="small"
              clearable
              style="width: 140px"
              :placeholder="t('users.labelsFilterAll')"
              @change="search"
            >
              <el-option v-for="label in labels" :key="label" :label="label" :value="label" />
            </el-select>
            <el-input
              v-model="keyword"
              size="small"
              clearable
              :placeholder="t('users.searchPlaceholder')"
              style="width: 200px"
              @keyup.enter="search"
              @clear="search"
            />
            <el-button size="small" type="primary" @click="search">{{ t('common.search') }}</el-button>
            <el-dropdown trigger="click" @command="onBatchCommand" :disabled="!selected.length">
              <el-button size="small" type="primary" :disabled="!selected.length">
                {{ selected.length ? t('users.batchMenu', { n: selected.length }) : t('users.batchMenuEmpty') }}
                <el-icon class="el-icon--right"><arrow-down /></el-icon>
              </el-button>
              <template #dropdown>
                <el-dropdown-menu>
                  <el-dropdown-item command="labels">{{ t('users.batchLabels') }}</el-dropdown-item>
                  <el-dropdown-item command="quota">{{ t('users.batchQuota') }}</el-dropdown-item>
                  <el-dropdown-item v-if="hasPending" command="approve" divided>
                    {{ t('users.batchApprove') }}
                  </el-dropdown-item>
                  <el-dropdown-item v-if="hasPending" command="reject">
                    {{ t('users.batchReject') }}
                  </el-dropdown-item>
                  <el-dropdown-item v-if="hasActive" command="disable" divided>
                    {{ t('users.batchDisable') }}
                  </el-dropdown-item>
                  <el-dropdown-item v-if="hasInactive" command="enable">
                    {{ t('users.batchEnable') }}
                  </el-dropdown-item>
                  <el-dropdown-item v-if="hasNonAdmin" command="grantAdmin" divided>
                    {{ t('users.batchGrantAdmin') }}
                  </el-dropdown-item>
                  <el-dropdown-item v-if="hasAdmin" command="revokeAdmin">
                    {{ t('users.batchRevokeAdmin') }}
                  </el-dropdown-item>
                  <el-dropdown-item command="remove" divided>
                    <span class="batch-danger">{{ t('users.batchDelete') }}</span>
                  </el-dropdown-item>
                </el-dropdown-menu>
              </template>
            </el-dropdown>
          </div>
        </div>
      </template>

      <el-table
        v-loading="loading"
        :data="users"
        size="small"
        @selection-change="onSelectionChange"
      >
        <el-table-column type="selection" width="40" />
        <el-table-column :label="t('users.columnUser')" min-width="230">
          <template #default="{ row }">
            <div class="user-cell">
              <span class="user-cell__name" :title="row.username">{{ row.username }}</span>
              <span class="user-cell__count" :title="t('users.imageCountTitle', { n: row.image_count || 0 })">
                {{ row.image_count || 0 }}
              </span>
              <span v-if="row.nickname && row.nickname !== row.username" class="user-cell__nick">
                {{ row.nickname }}
              </span>
              <el-tag v-if="isSelf(row)" size="small" effect="plain">{{ t('users.me') }}</el-tag>
            </div>
          </template>
        </el-table-column>
        <el-table-column prop="email" :label="t('users.columnEmail')" min-width="170">
          <template #default="{ row }">{{ row.email || '-' }}</template>
        </el-table-column>
        <el-table-column :label="t('users.columnLabels')" width="112">
          <template #default="{ row }">
            <div v-if="displayLabels(row).length" class="user-labels">
              <el-tag
                v-for="label in displayLabels(row)"
                :key="label"
                size="small"
                effect="plain"
              >
                {{ label }}
              </el-tag>
            </div>
            <span v-else>-</span>
          </template>
        </el-table-column>
        <el-table-column :label="t('users.columnStatus')" width="88">
          <template #default="{ row }">
            <div class="user-status">
              <el-tag size="small" :type="metaOf(row.status).type">
                {{ metaOf(row.status).label }}
              </el-tag>
              <span
                v-if="row.status === -2 && row.status_reason"
                class="user-cell__nick"
                :title="row.status_reason"
              >
                {{ row.status_reason }}
              </span>
            </div>
          </template>
        </el-table-column>
        <el-table-column :label="t('users.columnRole')" width="80">
          <template #default="{ row }">
            <el-tag v-if="row.is_admin" size="small" type="danger" effect="plain">
              {{ t('users.roleAdmin') }}
            </el-tag>
            <span v-else class="user-cell__nick">{{ t('users.roleUser') }}</span>
          </template>
        </el-table-column>
        <el-table-column :label="t('users.columnRegisteredAt')" width="162">
          <template #default="{ row }">{{ formatTime(row.created_at) }}</template>
        </el-table-column>
        <el-table-column :label="t('users.columnQuota')" min-width="150">
          <template #default="{ row }">
            <span :title="t('users.quotaTitle')">{{ quotaText(row) }}</span>
          </template>
        </el-table-column>
        <template #empty>
          <el-empty :description="t('users.empty')" :image-size="60" />
        </template>
      </el-table>

      <div v-if="total" class="image-pager">
        <el-pagination
          :current-page="page"
          :page-size="pageSize"
          :page-sizes="PAGE_SIZE_OPTIONS"
          :total="total"
          layout="total, sizes, prev, pager, next, jumper"
          background
          @current-change="changePage"
          @size-change="changeSize"
        />
      </div>
    </el-card>

    <el-dialog v-model="rejectDialog" :title="t('users.rejectTitle')" width="440px">
      <el-form label-position="top">
        <el-form-item :label="t('users.rejectReason')">
          <el-input
            v-model="rejectReason"
            type="textarea"
            :rows="3"
            maxlength="200"
            show-word-limit
            :placeholder="t('users.rejectReasonPlaceholder')"
          />
        </el-form-item>
      </el-form>
      <p class="hint">
        {{ t('users.rejectHint') }}
      </p>
      <template #footer>
        <el-button @click="rejectDialog = false">{{ t('common.cancel') }}</el-button>
        <el-button type="danger" @click="confirmReject">{{ t('users.confirmReject') }}</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="labelDialog" :title="t('users.labelDialogTitle')" width="460px">
      <p class="hint">{{ t('users.labelSelected', { n: labelTargets.length }) }}</p>
      <el-radio-group v-model="labelMode" size="small">
        <el-radio-button :value="'add'">{{ t('users.labelModeAdd') }}</el-radio-button>
        <el-radio-button :value="'remove'">{{ t('users.labelModeRemove') }}</el-radio-button>
        <el-radio-button :value="'replace'">{{ t('users.labelModeReplace') }}</el-radio-button>
      </el-radio-group>
      <el-select
        v-model="labelDraft"
        multiple
        filterable
        allow-create
        default-first-option
        style="width: 100%; margin-top: 12px"
        :placeholder="t('users.labelPickerPlaceholder')"
      >
        <el-option v-for="label in labels" :key="label" :label="label" :value="label" />
      </el-select>
      <p class="hint" style="margin-top: 8px">
        {{ labelMode === 'replace' ? t('users.labelReplaceHint') : t('users.labelFormatHint') }}
      </p>
      <template #footer>
        <el-button @click="labelDialog = false">{{ t('common.cancel') }}</el-button>
        <el-button type="primary" :loading="labelSaving" @click="confirmLabels">
          {{ t('common.save') }}
        </el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="quotaDialog" :title="t('users.quotaDialogTitle')" width="460px">
      <p class="hint">{{ t('users.quotaSelected', { n: quotaTargets.length }) }}</p>
      <el-form label-position="top">
        <el-form-item :label="t('users.quotaBytes')">
          <el-input
            v-model="quotaBytes"
            type="number"
            min="0"
            step="any"
            :placeholder="t('users.quotaBytesPlaceholder')"
          />
        </el-form-item>
        <el-form-item :label="t('users.quotaCount')">
          <el-input
            v-model="quotaCount"
            type="number"
            min="1"
            :placeholder="t('users.quotaCountPlaceholder')"
          />
        </el-form-item>
      </el-form>
      <p class="hint">{{ t('users.quotaHint') }}</p>
      <template #footer>
        <el-button @click="quotaDialog = false">{{ t('common.cancel') }}</el-button>
        <el-button type="primary" :loading="quotaSaving" @click="confirmQuota">
          {{ t('common.save') }}
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.user-labels {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.batch-danger {
  color: var(--el-color-danger);
}
</style>
