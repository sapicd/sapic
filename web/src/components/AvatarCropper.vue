<script setup>
import { computed, reactive, ref, watch } from 'vue'

import { api, errorMessage } from '@/api/client'
import { t } from '@/i18n'

defineProps({
  modelValue: { type: Boolean, default: false },
})

const emit = defineEmits(['update:modelValue', 'uploaded'])

//: 预览窗口与导出尺寸；两者比例一致，裁剪结果与预览所见即所得。
const VIEW = 240
const OUTPUT = 320
const MAX_ZOOM = 3

const fileInput = ref(null)
const picture = ref(null)
const imageUrl = ref('')
const zoom = ref(1)
const offset = reactive({ x: 0, y: 0 })
const dragging = ref(null)
const uploading = ref(false)

//: URL 模式
const mode = ref('file')  // 'file' | 'url'
const urlInput = ref('')
const urlLoading = ref(false)
const urlCrossOrigin = ref(false)  // CORS 阻止时显示直传按钮
const urlLoaded = ref(false)  // 当前图片来自 URL 且未裁剪，保存时可直接提交链接

const baseScale = computed(() => {
  if (!picture.value) return 1
  return Math.max(
    VIEW / picture.value.naturalWidth,
    VIEW / picture.value.naturalHeight,
  )
})

//: 图片按「铺满裁剪框」的比例定位，拖拽与缩放都叠加在中心对齐之上。
const display = computed(() => {
  if (!picture.value) return { width: VIEW, height: VIEW, left: 0, top: 0 }
  const scale = baseScale.value * zoom.value
  const width = picture.value.naturalWidth * scale
  const height = picture.value.naturalHeight * scale
  return {
    width,
    height,
    left: (VIEW - width) / 2 + offset.x,
    top: (VIEW - height) / 2 + offset.y,
  }
})

function clampOffsets() {
  const maxX = Math.max(0, (display.value.width - VIEW) / 2)
  const maxY = Math.max(0, (display.value.height - VIEW) / 2)
  offset.x = Math.min(maxX, Math.max(-maxX, offset.x))
  offset.y = Math.min(maxY, Math.max(-maxY, offset.y))
}

watch(zoom, clampOffsets)

function pickFile() {
  fileInput.value?.click()
}

function onFileChange(event) {
  const file = event.target.files?.[0]
  event.target.value = ''
  if (!file) return
  if (!file.type.startsWith('image/')) {
    ElMessage.warning(t('settings.avatarSelectFile'))
    return
  }
  urlLoaded.value = false
  if (imageUrl.value) URL.revokeObjectURL(imageUrl.value)
  imageUrl.value = URL.createObjectURL(file)
  const next = new Image()
  next.onload = () => {
    picture.value = next
    zoom.value = 1
    offset.x = 0
    offset.y = 0
  }
  next.src = imageUrl.value
}

//: 从 URL 加载图片到裁剪器；跨域图片走 crossorigin 请求。
async function onLoadUrl() {
  const url = urlInput.value.trim()
  if (!url) {
    ElMessage.warning(t('settings.avatarSelectFirst'))
    return
  }
  urlLoading.value = true
  urlCrossOrigin.value = false

  const img = new Image()
  img.crossOrigin = 'anonymous'
  //: 不少图床按 Referer 做防盗链（localhost 不在白名单会被 403），预览请求不带来源页。
  img.referrerPolicy = 'no-referrer'
  const loaded = await new Promise((resolve) => {
    img.onload = () => resolve(true)
    img.onerror = () => resolve(false)
    img.src = url
  })

  if (!loaded) {
    urlLoading.value = false
    ElMessage.warning(t('settings.avatarUploadFailed'))
    return
  }

  //: 检测跨域是否真的可用（crossOrigin 设置后某些服务器可能不返回 ACAO 头）。
  try {
    const canvas = document.createElement('canvas')
    canvas.width = 1
    canvas.height = 1
    const ctx = canvas.getContext('2d')
    ctx.drawImage(img, 0, 0, 1, 1)
    canvas.toDataURL()
  } catch {
    urlCrossOrigin.value = true
    urlLoading.value = false
    return
  }

  //: 跨域没问题，把图片放入裁剪器。
  if (imageUrl.value) URL.revokeObjectURL(imageUrl.value)
  imageUrl.value = url
  picture.value = img
  zoom.value = 1
  offset.x = 0
  offset.y = 0
  urlLoaded.value = true
  urlLoading.value = false
}

//: CORS 阻止裁剪时走直传：把 URL 发给后端，由后端下载后设为头像。
async function uploadUrlDirect(url = urlInput.value.trim()) {
  if (!url) return
  const form = new FormData()
  form.append('url', url)
  uploading.value = true
  try {
    const data = await api.post('/auth/avatar', { form })
    emit('uploaded', data)
    close()
  } catch (error) {
    ElMessage.error(errorMessage(error, t('settings.avatarUploadFailed')))
  } finally {
    uploading.value = false
  }
}

function onPointerDown(event) {
  if (!picture.value) return
  dragging.value = {
    x: event.clientX,
    y: event.clientY,
    offsetX: offset.x,
    offsetY: offset.y,
  }
  event.currentTarget.setPointerCapture?.(event.pointerId)
}

function onPointerMove(event) {
  if (!dragging.value) return
  offset.x = dragging.value.offsetX + (event.clientX - dragging.value.x)
  offset.y = dragging.value.offsetY + (event.clientY - dragging.value.y)
  clampOffsets()
}

function onPointerUp() {
  dragging.value = null
}

function reset() {
  if (imageUrl.value) URL.revokeObjectURL(imageUrl.value)
  imageUrl.value = ''
  picture.value = null
  zoom.value = 1
  offset.x = 0
  offset.y = 0
  mode.value = 'file'
  urlInput.value = ''
  urlCrossOrigin.value = false
  urlLoaded.value = false
}

function close() {
  emit('update:modelValue', false)
}

async function confirm() {
  if (!picture.value) {
    ElMessage.warning(t('settings.avatarSelectFirst'))
    return
  }
  //: URL 图片未经裁剪时直接提交链接，省掉前端重绘与文件上传。
  if (urlLoaded.value && zoom.value === 1 && offset.x === 0 && offset.y === 0) {
    return uploadUrlDirect(imageUrl.value)
  }
  const canvas = document.createElement('canvas')
  canvas.width = OUTPUT
  canvas.height = OUTPUT
  const context = canvas.getContext('2d')
  const ratio = OUTPUT / VIEW
  context.fillStyle = '#ffffff'
  context.fillRect(0, 0, OUTPUT, OUTPUT)
  context.drawImage(
    picture.value,
    display.value.left * ratio,
    display.value.top * ratio,
    display.value.width * ratio,
    display.value.height * ratio,
  )

  const blob = await new Promise((resolve) =>
    canvas.toBlob(resolve, 'image/png'),
  )
  if (!blob) {
    ElMessage.error(t('settings.avatarCropFailed'))
    return
  }

  const form = new FormData()
  form.append('file', new File([blob], 'avatar.png', { type: 'image/png' }))
  uploading.value = true
  try {
    const data = await api.post('/auth/avatar', { form })
    emit('uploaded', data)
    close()
  } catch (error) {
    ElMessage.error(errorMessage(error, t('settings.avatarUploadFailed')))
  } finally {
    uploading.value = false
  }
}
</script>

<template>
  <el-dialog
    :model-value="modelValue"
    :title="$t('settings.uploadAvatar')"
    width="360px"
    :close-on-click-modal="false"
    @update:model-value="close"
    @closed="reset"
  >
    <div class="avatar-crop">
      <!-- 模式切换 -->
      <div class="avatar-crop__tabs">
        <button
          type="button"
          class="avatar-crop__tab"
          :class="{ 'is-active': mode === 'file' }"
          @click="mode = 'file'"
        >
          {{ $t('settings.avatarSelect') }}
        </button>
        <button
          type="button"
          class="avatar-crop__tab"
          :class="{ 'is-active': mode === 'url' }"
          @click="mode = 'url'"
        >
          {{ $t('settings.avatarUrlSource') }}
        </button>
      </div>

      <!-- URL 输入 -->
      <div v-if="mode === 'url'" class="avatar-crop__url">
        <el-input
          v-model="urlInput"
          size="small"
          :placeholder="$t('settings.avatarUrlPlaceholder')"
          :disabled="urlLoading"
          clearable
        />
        <el-button
          size="small"
          type="primary"
          :loading="urlLoading"
          :disabled="!urlInput.trim()"
          @click="onLoadUrl"
        >
          {{ $t('settings.avatarUrlLoad') }}
        </el-button>
      </div>

      <!-- 裁剪区域 -->
      <div
        class="avatar-crop__viewport"
        @pointerdown="onPointerDown"
        @pointermove="onPointerMove"
        @pointerup="onPointerUp"
        @pointercancel="onPointerUp"
      >
        <img
          v-if="imageUrl"
          class="avatar-crop__image"
          :src="imageUrl"
          :style="{
            width: `${display.width}px`,
            height: `${display.height}px`,
            left: `${display.left}px`,
            top: `${display.top}px`,
          }"
          alt=""
          draggable="false"
        />
        <button
          v-else-if="mode === 'file'"
          type="button"
          class="avatar-crop__empty"
          @click="pickFile"
        >
          {{ $t('settings.avatarClickToSelect') }}
        </button>
      </div>

      <el-slider
        v-model="zoom"
        :min="1"
        :max="MAX_ZOOM"
        :step="0.05"
        :disabled="!imageUrl"
      />

      <input
        ref="fileInput"
        type="file"
        accept="image/*"
        class="avatar-crop__input"
        @change="onFileChange"
      />

      <div class="form-actions">
        <el-button v-if="mode === 'file'" size="small" @click="pickFile">
          {{ imageUrl ? $t('settings.avatarReselect') : $t('settings.avatarSelect') }}
        </el-button>
        <span class="form-actions__meta">{{ $t('settings.avatarDragHint') }}</span>
      </div>
    </div>

    <template #footer>
      <el-button @click="close">{{ $t('common.cancel') }}</el-button>
      <el-button
        v-if="urlCrossOrigin"
        type="primary"
        :loading="uploading"
        :disabled="!urlInput.trim()"
        @click="uploadUrlDirect"
      >
        {{ $t('settings.avatarSave') }}
      </el-button>
      <el-button
        v-else
        type="primary"
        :loading="uploading"
        :disabled="!imageUrl"
        @click="confirm"
      >
        {{ $t('settings.avatarSave') }}
      </el-button>
    </template>
  </el-dialog>
</template>