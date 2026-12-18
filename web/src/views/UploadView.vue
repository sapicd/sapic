<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'

import { api, errorMessage } from '@/api/client'
import HookSlot from '@/components/hook/HookSlot.vue'
import { t } from '@/i18n'
import { useSessionStore } from '@/stores/session'
import { useSiteStore } from '@/stores/site'
import { albumName } from '@/utils/album'

const router = useRouter()
const session = useSessionStore()
const site = useSiteStore()

const statusText = computed(() => ({
  ready: t('upload.statusReady'),
  uploading: t('upload.statusUploading'),
  fail: t('upload.statusFail'),
}))

//: 粘贴得来的文件常常没有文件名或扩展名（如截图），按 MIME 补全，后端按后缀校验白名单。
const MIME_EXT = {
  'image/jpeg': 'jpg',
  'image/png': 'png',
  'image/gif': 'gif',
  'image/webp': 'webp',
  'image/bmp': 'bmp',
  'image/svg+xml': 'svg',
  'image/x-icon': 'ico',
  'image/heic': 'heic',
  'image/heif': 'heif',
  'image/avif': 'avif',
  'video/mp4': 'mp4',
  'video/webm': 'webm',
  'video/quicktime': 'mov',
  'video/x-m4v': 'm4v',
  'video/x-msvideo': 'avi',
}

const uploadRef = ref(null)
const albums = ref([])
const albumId = ref(null)
const fileList = ref([])
const urlList = ref([])
const uploading = ref(false)
const uploaded = ref([])
//: 有效期以天为单位（0 = 永久），提交时换算成后端要的秒数。
const expireDays = ref(0)

//: 常见时长；站点设了上限时按上限过滤，「永久」也随之隐藏。
const EXPIRE_PRESETS = [1, 7, 30, 90, 365]
const expireOptions = computed(() => {
  const max = site.imageExpireMaxDays
  const preferred = site.imageExpireDefaultDays
  const days = EXPIRE_PRESETS.filter((day) => !max || day <= max)
  for (const extra of [max, preferred]) {
    if (extra && (!max || extra <= max) && !days.includes(extra)) days.push(extra)
  }
  days.sort((a, b) => a - b)
  const options = days.map((day) => ({ label: t('upload.days', { n: day }), value: day }))
  if (!max) options.unshift({ label: t('upload.forever'), value: 0 })
  return options
})

//: 站点设了上限时没有「永久」可选，默认就给到上限；否则用站点默认值。
function initialExpireDays() {
  if (site.imageExpireDefaultDays) return site.imageExpireDefaultDays
  return site.imageExpireMaxDays || 0
}

watch(
  () => site.loaded,
  (loaded) => {
    if (loaded) expireDays.value = initialExpireDays()
  },
  { immediate: true },
)

const pendingTotal = computed(() => fileList.value.length + urlList.value.length)

//: 上传区的尺寸提示随站点配置变化，拼成一句话交给词表插值。
const zoneHint = computed(() =>
  t(site.allowVideo ? 'upload.zoneHintVideo' : 'upload.zoneHint', {
    kind: t(site.allowVideo ? 'upload.kindBoth' : 'upload.kindImage'),
    image: site.uploadImageMaxSize,
    video: site.uploadVideoMaxSize,
    count: site.uploadCountLimit,
  }),
)

//: 站点冻结上传时只封入口，历史图片的浏览、编辑与删除都不受影响。
const uploadFrozen = computed(() => !site.uploadEnabled)

//: 只有自己的相册和被授予「可编辑」的共享相册能作为上传目标。
const uploadableAlbums = computed(() =>
  albums.value.filter(
    (album) => album.role === 'owner' || album.permission === 'write',
  ),
)

//: 顶部下拉留空时走账号设置里的默认相册；把名字写进提示，避免看着像没生效。
const defaultAlbumName = computed(() => {
  const id = session.settings.default_album_id
  if (!id) return ''
  const album = uploadableAlbums.value.find((item) => String(item.id) === String(id))
  return album ? albumName(album) : ''
})
const albumPlaceholder = computed(() =>
  defaultAlbumName.value
    ? t('upload.albumPlaceholderNamed', { name: defaultAlbumName.value })
    : t('upload.albumPlaceholder'),
)

//: 文件与链接共用单次上传数量上限。
function remainingSlots() {
  return Math.max(site.uploadCountLimit - pendingTotal.value, 0)
}

function onExceed() {
  ElMessage.warning(t('upload.tooMany', { n: site.uploadCountLimit }))
}

//: 新加入的文件默认跟随顶部「默认上传相册」，之后可逐个改成别的相册。
//: on-change 在文件加入时会触发，只在未赋值时写入，避免覆盖用户的逐个选择。
function onFileChange(file) {
  if (file.albumId === undefined || file.albumId === null) {
    file.albumId = albumId.value || null
  }
}

//: accept 现在是给系统选择器看的 MIME 列表，前端校验按站点后缀白名单比对文件名。
function isAccepted(name) {
  const lower = (name || '').toLowerCase()
  return site.uploadExts.some((ext) => lower.endsWith(`.${ext}`))
}

function pasteName(raw) {
  const name = raw.name || ''
  if (/\.[^./\\]+$/.test(name)) return name
  const ext = MIME_EXT[(raw.type || '').toLowerCase()] || ''
  return `pasted-${Date.now()}${ext ? `.${ext}` : ''}`
}

//: 粘贴的文件交回 el-upload 托管，才能复用数量限制、on-change 与列表渲染。
function onPaste(event) {
  const data = event.clipboardData
  if (!data) return
  if (uploadFrozen.value) {
    //: 冻结期间连「攒进待上传列表」也拦掉，避免用户排一堆任务后集体失败。
    if (!isEditableTarget(event.target)) {
      event.preventDefault()
      ElMessage.warning(t('upload.frozen'))
    }
    return
  }
  let raws = []
  for (const item of data.items) {
    if (item.kind !== 'file') continue
    const raw = item.getAsFile()
    if (raw) raws.push(raw)
  }
  //: 部分浏览器只把文件放在 files 里，items 拿不到，这里兜底。
  if (!raws.length && data.files?.length) raws = [...data.files]

  if (!raws.length) {
    //: 纯文本粘贴：只接管图片链接，输入框里的粘贴与普通文本照常处理。
    if (isEditableTarget(event.target)) return
    const url = parseImageUrl((data.getData('text/plain') || '').trim())
    if (!url) return
    event.preventDefault()
    addUrl(url)
    return
  }
  event.preventDefault()
  if (uploading.value) {
    ElMessage.warning(t('upload.busy'))
    return
  }

  const room = remainingSlots()
  if (!room) {
    ElMessage.warning(t('upload.tooMany', { n: site.uploadCountLimit }))
    return
  }
  const pending = raws.slice(0, room)
  if (pending.length < raws.length) {
    ElMessage.warning(t('upload.tooManyIgnored', { n: site.uploadCountLimit }))
  }

  let added = 0
  for (const raw of pending) {
    const name = pasteName(raw)
    if (!isAccepted(name)) {
      ElMessage.warning(t('upload.unsupportedPaste', { name }))
      continue
    }
    uploadRef.value?.handleStart(new File([raw], name, { type: raw.type }))
    added += 1
  }
  if (added) ElMessage.success(t('upload.pastedAdded', { n: added }))
}

function isEditableTarget(target) {
  const tag = target?.tagName
  return tag === 'INPUT' || tag === 'TEXTAREA' || Boolean(target?.isContentEditable)
}

//: 只接管后缀在白名单内的链接，普通网页链接照常按文本处理。
function parseImageUrl(text) {
  if (!text || /\s/.test(text)) return null
  let url
  try {
    url = new URL(text)
  } catch (error) {
    return null
  }
  if (url.protocol !== 'http:' && url.protocol !== 'https:') return null
  if (!isAccepted(url.pathname)) return null
  return url
}

function urlName(url) {
  const last = url.pathname.split('/').pop() || ''
  try {
    return decodeURIComponent(last) || url.hostname
  } catch (error) {
    return last || url.hostname
  }
}

//: 链接不上传到浏览器，只登记 URL，由后端抓取，避免跨域与防盗链问题。
function addUrl(url) {
  if (uploading.value) {
    ElMessage.warning(t('upload.busy'))
    return
  }
  if (!remainingSlots()) {
    ElMessage.warning(t('upload.tooMany', { n: site.uploadCountLimit }))
    return
  }
  const href = url.toString()
  if (urlList.value.some((item) => item.url === href)) {
    ElMessage.info(t('upload.urlDuplicate'))
    return
  }
  urlList.value.push({ url: href, name: urlName(url), status: 'ready' })
  ElMessage.success(t('upload.urlAdded'))
}

function removeUrl(index) {
  urlList.value.splice(index, 1)
}

function removeFile(index) {
  fileList.value.splice(index, 1)
}

function clearFiles() {
  fileList.value = []
  urlList.value = []
}

async function loadAlbums() {
  if (!session.authenticated) {
    albums.value = []
    return
  }
  try {
    const data = await api.get('/albums')
    albums.value = data?.items || []
  } catch (error) {
    albums.value = []
  }
}

//: 失败原因记在条目上：toast 几秒就没了，列表里还得能看见为什么没传上去。
function failUpload(item, error) {
  const reason =
    error?.code === 'FORBIDDEN' && !session.authenticated
      ? t('upload.anonymousForbidden')
      : errorMessage(error)
  item.status = 'fail'
  item.error = reason
  ElMessage.error(t('upload.uploadFailed', { name: item.name, message: reason }))
  return 'fail'
}

async function uploadOne(item) {
  item.status = 'uploading'
  item.error = ''
  const form = new FormData()
  form.append('file', item.raw)
  const target = item.albumId || albumId.value
  if (target) form.append('album_id', String(target))
  if (expireDays.value) form.append('expire', String(expireDays.value * 86400))

  try {
    const data = await api.post('/upload', { form })
    if (data?.image) uploaded.value.unshift(data.image)
    item.status = 'success'
    item.percentage = 100
    return 'ok'
  } catch (error) {
    return failUpload(item, error)
  }
}

async function uploadRemote(item) {
  item.status = 'uploading'
  item.error = ''
  const form = new FormData()
  form.append('url', item.url)
  if (albumId.value) form.append('album_id', String(albumId.value))
  if (expireDays.value) form.append('expire', String(expireDays.value * 86400))

  try {
    const data = await api.post('/upload', { form })
    if (data?.image) uploaded.value.unshift(data.image)
    item.status = 'success'
    return 'ok'
  } catch (error) {
    return failUpload(item, error)
  }
}

async function startUpload() {
  if (uploadFrozen.value) {
    ElMessage.warning(t('upload.frozen'))
    return
  }
  const pendingFiles = fileList.value.filter((item) => item.status !== 'success')
  const pendingUrls = urlList.value.filter((item) => item.status !== 'success')
  if (!pendingFiles.length && !pendingUrls.length) {
    ElMessage.warning(t('upload.needFiles'))
    return
  }

  uploading.value = true
  let done = 0
  try {
    //: 逐个上传，避免一次并发全部请求把后端与带宽打满。
    //: 成功的从队列里移走，失败的留在列表里（原因写在条目上）。
    for (const item of pendingFiles) {
      if ((await uploadOne(item)) !== 'ok') continue
      const index = fileList.value.indexOf(item)
      if (index >= 0) fileList.value.splice(index, 1)
      done += 1
    }
    for (const item of pendingUrls) {
      if ((await uploadRemote(item)) !== 'ok') continue
      const index = urlList.value.indexOf(item)
      if (index >= 0) urlList.value.splice(index, 1)
      done += 1
    }
  } finally {
    uploading.value = false
  }
  if (done) ElMessage.success(t('upload.done', { n: done }))
}

async function copy(text) {
  try {
    await navigator.clipboard.writeText(text)
    ElMessage.success(t('common.copiedToast'))
  } catch (error) {
    ElMessage.warning(t('common.copyFailed'))
  }
}

function absolute(url) {
  return new URL(url, window.location.origin).toString()
}

//: 无后端封面时用媒体片段跳到 0.1 秒，让浏览器把首帧渲染成缩略图。
function videoPreviewSrc(item) {
  return `${item.src}#t=0.1`
}

onMounted(() => {
  loadAlbums()
  //: 首页任意位置粘贴即可加入待上传列表，不要求焦点落在上传区。
  window.addEventListener('paste', onPaste)
})

onBeforeUnmount(() => {
  window.removeEventListener('paste', onPaste)
})
</script>

<template>
  <div class="upload-hero">
    <h1 class="upload-hero__title">{{ t('upload.title') }}</h1>
    <p class="upload-hero__desc">
      {{ site.uploadNotice || t('upload.descDefault') }}
    </p>

    <el-alert
      v-if="uploadFrozen"
      class="upload-hero__tip"
      type="warning"
      show-icon
      :closable="false"
      :title="t('upload.frozen')"
      :description="t('upload.frozenDesc')"
    />

    <el-alert
      v-if="!session.authenticated"
      class="upload-hero__tip"
      type="info"
      show-icon
      :closable="false"
      :title="t('upload.guestTitle')"
    >
      <span>
        {{
          t('upload.guestDesc', {
            action: site.allowRegister ? t('auth.signUp') : t('auth.signIn'),
          })
        }}
      </span>
      <router-link :to="{ name: 'login', query: { redirect: '/' } }">
        {{ t('auth.signIn') }}
      </router-link>
    </el-alert>

    <div class="upload-hero__toolbar">
      <template v-if="session.authenticated">
        <span class="upload-hero__label">{{ t('upload.defaultAlbum') }}</span>
        <el-select
          v-model="albumId"
          :placeholder="albumPlaceholder"
          clearable
          style="width: 220px"
        >
          <el-option
            v-for="album in uploadableAlbums"
            :key="album.id"
            :label="albumName(album)"
            :value="album.id"
          />
        </el-select>
      </template>
      <span class="upload-hero__label">{{ t('upload.expire') }}</span>
      <el-select v-model="expireDays" style="width: 150px">
        <el-option
          v-for="option in expireOptions"
          :key="option.value"
          :label="option.label"
          :value="option.value"
        />
      </el-select>
      <span class="upload-hero__label upload-hero__label--hint">
        {{ expireDays ? t('upload.expireHint') : t('upload.expireHintPending') }}
      </span>
    </div>

    <el-upload
      ref="uploadRef"
      v-model:file-list="fileList"
      drag
      multiple
      :auto-upload="false"
      :disabled="uploading || uploadFrozen"
      :accept="site.uploadAccept"
      :limit="site.uploadCountLimit"
      :on-exceed="onExceed"
      :on-change="onFileChange"
    >
      <div class="upload-zone__icon">
        <el-icon><UploadFilled /></el-icon>
      </div>
      <div class="upload-zone__text">
        {{ t('upload.zoneTextBefore') }}<em>{{ t('upload.clickToSelect') }}</em
        >{{ t('upload.zoneTextAfter') }}
      </div>
      <div class="upload-zone__hint">{{ zoneHint }}</div>
      <div class="upload-zone__note">{{ t('upload.zoneNote') }}</div>

      <template #file="{ file, index }">
        <div class="upload-item">
          <span class="upload-item__name" :title="file.name">{{ file.name }}</span>
          <el-select
            v-if="session.authenticated"
            v-model="file.albumId"
            size="small"
            class="upload-item__album"
            :placeholder="t('upload.followDefaultAlbum')"
            clearable
            :disabled="uploading"
          >
            <el-option
              v-for="album in uploadableAlbums"
              :key="album.id"
              :label="albumName(album)"
              :value="album.id"
            />
          </el-select>
          <span class="upload-item__status">
            {{ statusText[file.status] || '' }}
          </span>
          <span v-if="file.error" class="upload-item__error">{{ file.error }}</span>
          <el-button
            link
            type="danger"
            size="small"
            :disabled="uploading"
            @click="removeFile(index)"
          >
            {{ t('common.remove') }}
          </el-button>
        </div>
      </template>
    </el-upload>

    <div v-if="urlList.length" class="upload-remote">
      <div v-for="(item, index) in urlList" :key="item.url" class="upload-item">
        <el-tag size="small" type="info">URL</el-tag>
        <span class="upload-item__name" :title="item.url">{{ item.name }}</span>
        <span class="upload-item__status">
          {{ statusText[item.status] || '' }}
        </span>
        <span v-if="item.error" class="upload-item__error">{{ item.error }}</span>
        <el-button
          link
          type="danger"
          size="small"
          :disabled="uploading"
          @click="removeUrl(index)"
        >
          {{ t('common.remove') }}
        </el-button>
      </div>
    </div>

    <div class="upload-hero__toolbar">
      <el-button
        type="primary"
        :loading="uploading"
        :disabled="!pendingTotal || uploadFrozen"
        @click="startUpload"
      >
        {{ pendingTotal ? t('upload.startCount', { n: pendingTotal }) : t('upload.start') }}
      </el-button>
      <el-button :disabled="uploading || !pendingTotal" @click="clearFiles">
        {{ t('upload.clear') }}
      </el-button>
    </div>

    <div v-if="uploaded.length" class="upload-results">
      <div v-for="item in uploaded" :key="item.sha" class="upload-result">
        <video
          v-if="item.is_video"
          class="upload-result__thumb"
          :src="videoPreviewSrc(item)"
          muted
          playsinline
          preload="metadata"
        />
        <el-image v-else class="upload-result__thumb" :src="item.src" fit="cover" />
        <div class="upload-result__body">
          <div class="upload-result__name" :title="item.filename">{{ item.filename }}</div>
          <div class="upload-result__link" :title="absolute(item.src)">
            {{ absolute(item.src) }}
          </div>
        </div>
        <!--: 两个按钮单独成块：窄屏折行时才能整块落到链接下方并靠右，不至于夹在链接后面把链接挤断。 -->
        <div class="upload-result__actions">
          <el-button type="primary" plain size="small" @click="copy(absolute(item.src))">
            {{ t('common.copyLink') }}
          </el-button>
          <el-button
            size="small"
            text
            @click="router.push({ name: 'image-detail', params: { sha: item.sha } })"
          >
            {{ t('upload.detail') }}
          </el-button>
        </div>
      </div>
    </div>

    <!--: 样式类直接给 HookSlot：它的根元素自带 `v-if="blocks.length"`，
        没有钩子节点时整块不存在，不会像外包一层 div 那样留下白底空条。 -->
    <HookSlot
      v-if="session.authenticated"
      class="upload-hook"
      slot="upload.after"
      show-title
    />
  </div>
</template>
