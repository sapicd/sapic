<script setup>
import { computed, inject, onMounted, ref } from 'vue'

import { api } from '@/api/client'
import { hasKey, t } from '@/i18n'

import { nodeText } from './text'

const props = defineProps({
  node: { type: Object, required: true },
})

const runtime = inject('hookRuntime')
const options = ref(props.node.options || [])

//: 数字框不铺满：跟着表单宽度拉伸会让 spinner 漂到很远，也和旁边的说明文字对不齐；
//: 定宽后「标签 — 输入框 — 下方说明」三段紧凑，钩子里 5、40 这类短数字也够用。
const numberWidth = '180px'

//: select/radio 的选项文案也走词表：按 value 查 hooks.<hook>.fields.<key>.options.<value>，
//: 词表没有（钩子未提供译文）时回落选项自带的 label。
function optionLabel(option) {
  const hook = runtime?.hook
  if (hook && props.node.key && option?.value !== undefined) {
    const scoped = `hooks.${hook}.fields.${props.node.key}.options.${option.value}`
    if (hasKey(scoped)) return t(scoped)
  }
  return option.label
}

const value = computed({
  get: () => runtime.values[props.node.key],
  set: (next) => {
    runtime.values[props.node.key] = next
  },
})

//: file 节点：值存 File 数组，提交时由 HookBlock 走 multipart。
const fileInput = ref(null)
const selected = computed(() => (Array.isArray(value.value) ? value.value : []))
const pickLabel = computed(() =>
  t(node.directory ? 'hooks.folderPick' : 'hooks.filePick'),
)
const summary = computed(() => {
  if (!selected.value.length) return t('hooks.fileEmpty')
  const bytes = selected.value.reduce((sum, file) => sum + (file.size || 0), 0)
  return t('hooks.fileSelected', {
    count: selected.value.length,
    size: formatSize(bytes),
  })
})

function formatSize(bytes) {
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
  if (bytes >= 1024) return `${Math.round(bytes / 1024)} KB`
  return `${bytes} B`
}

//: accept 支持 `image/*`、`.png` 与完整 MIME；目录选择时浏览器只按后缀过滤。
function matchesAccept(file, accept) {
  return accept.split(',').some((rule) => {
    const item = rule.trim().toLowerCase()
    if (!item) return false
    if (item.startsWith('.')) return (file.name || '').toLowerCase().endsWith(item)
    if (item.endsWith('/*')) return (file.type || '').toLowerCase().startsWith(item.slice(0, -1))
    return (file.type || '').toLowerCase() === item
  })
}

function openPicker() {
  fileInput.value?.click()
}

function clearFiles() {
  value.value = []
}

function onFilesPicked(event) {
  const input = event.target
  const picked = Array.from(input.files || [])
  //: 清空 input 才能再次选同一批文件（改配置后重选很常见）。
  input.value = ''

  let files = props.node.accept ? picked.filter((file) => matchesAccept(file, props.node.accept)) : picked
  if (!files.length) {
    ElMessage.warning(t('hooks.fileNoMatch'))
    return
  }

  const maxFiles = props.node.max_files || 0
  if (maxFiles > 0 && files.length > maxFiles) {
    ElMessage.warning(t('hooks.fileTooMany', { max: maxFiles }))
    files = files.slice(0, maxFiles)
  }

  const maxBytes = props.node.max_bytes || 0
  if (maxBytes > 0) {
    const kept = []
    let total = 0
    for (const file of files) {
      if (total + (file.size || 0) > maxBytes) break
      kept.push(file)
      total += file.size || 0
    }
    if (kept.length !== files.length) {
      ElMessage.warning(t('hooks.fileTooLarge', { size: formatSize(maxBytes) }))
      files = kept
    }
  }
  if (!files.length) {
    ElMessage.warning(t('hooks.fileNoMatch'))
    return
  }
  value.value = files
}

onMounted(async () => {
  if (props.node.type !== 'select' || !props.node.source) return
  if (options.value.length) return
  try {
    const data = await api.get(`/hooks/${runtime.hook}/data/${props.node.source}`)
    options.value = (data?.items || []).map((item) => ({
      label: item.label ?? item.name ?? item.value,
      value: item.value ?? item.name,
    }))
  } catch (error) {
    options.value = []
  }
})
</script>

<template>
  <div class="node-field">
    <label class="node-field__label" :class="{ 'is-required': node.required }">
      {{ nodeText(node, 'label', runtime?.hook) || node.key }}
    </label>
    <div class="node-field__control">
      <el-input
        v-if="node.type === 'input'"
        v-model="value"
        :placeholder="nodeText(node, 'placeholder', runtime?.hook)"
        :readonly="node.readonly"
        :disabled="node.disabled"
        :maxlength="node.maxlength"
        clearable
      >
        <template v-if="node.prefix" #prefix>{{ node.prefix }}</template>
        <template v-if="node.suffix" #suffix>{{ node.suffix }}</template>
      </el-input>

      <el-input
        v-else-if="node.type === 'password'"
        v-model="value"
        type="password"
        :placeholder="nodeText(node, 'placeholder', runtime?.hook)"
        :disabled="node.disabled"
        :show-password="node.reveal !== false"
      />

      <el-input
        v-else-if="node.type === 'textarea'"
        v-model="value"
        type="textarea"
        :rows="node.rows || 3"
        :placeholder="nodeText(node, 'placeholder', runtime?.hook)"
        :disabled="node.disabled"
        :maxlength="node.maxlength"
        :class="{ 'is-mono': node.mono }"
      />

      <el-input-number
        v-else-if="node.type === 'number'"
        v-model="value"
        :min="node.min"
        :max="node.max"
        :step="node.step || 1"
        :disabled="node.disabled"
        controls-position="right"
        :style="node.style || numberWidth"
      />

      <el-switch
        v-else-if="node.type === 'switch'"
        v-model="value"
        :disabled="node.disabled"
        :active-text="node.active_text"
        :inactive-text="node.inactive_text"
      />

      <el-select
        v-else-if="node.type === 'select'"
        v-model="value"
        :placeholder="nodeText(node, 'placeholder', runtime?.hook)"
        :disabled="node.disabled"
        :multiple="node.multiple"
        clearable
        style="width: 100%"
      >
        <el-option
          v-for="(option, index) in options"
          :key="index"
          :label="optionLabel(option)"
          :value="option.value"
          :disabled="option.disabled"
        />
      </el-select>

      <el-radio-group
        v-else-if="node.type === 'radio'"
        v-model="value"
        :disabled="node.disabled"
      >
        <el-radio
          v-for="(option, index) in options"
          :key="index"
          :value="option.value"
        >
          {{ optionLabel(option) }}
        </el-radio>
      </el-radio-group>

      <div v-else-if="node.type === 'file'" class="node-field__file">
        <input
          ref="fileInput"
          class="node-field__file-input"
          type="file"
          :accept="node.accept || undefined"
          :multiple="node.multiple !== false"
          :webkitdirectory="node.directory || undefined"
          :disabled="node.disabled"
          @change="onFilesPicked"
        />
        <div class="node-field__file-actions">
          <el-button size="small" :disabled="node.disabled" @click="openPicker">
            {{ pickLabel }}
          </el-button>
          <span class="node-field__file-summary">{{ summary }}</span>
          <el-button v-if="selected.length" size="small" link @click="clearFiles">
            {{ t('hooks.fileClear') }}
          </el-button>
        </div>
      </div>

      <div v-if="nodeText(node, 'help', runtime?.hook)" class="node-field__help">

        {{ nodeText(node, 'help', runtime?.hook) }}
      </div>
    </div>
  </div>
</template>
