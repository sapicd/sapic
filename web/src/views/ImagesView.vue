<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { api, errorMessage } from '@/api/client'
import { t } from '@/i18n'
import { useSessionStore } from '@/stores/session'
import { useSiteStore } from '@/stores/site'
import { albumName } from '@/utils/album'

const route = useRoute()
const router = useRouter()
const session = useSessionStore()
const site = useSiteStore()

//: 每页数量选项：默认 15 张（每行 5 个正好 3 行），分页器上可切换。
const PAGE_SIZE_OPTIONS = [15, 30, 60, 90]

const items = ref([])
const albums = ref([])
const albumId = ref(null)
//: 管理员默认也只看自己的图库，点「显示全站图片」才切到全站视图。
const allImages = ref(false)
const keyword = ref('')
const tag = ref('')
const page = ref(1)
const pageSize = ref(15)
const total = ref(0)
const loading = ref(false)
const loadingMore = ref(false)
const loadSentinel = ref(null)
let observer = null

//: 批量操作只针对当前已加载的图片，用 sha 数组保存选中项。
const selected = ref([])
//: 选择框与批量操作条默认隐藏，点了「批量处理」才进入多选模式。
const batchMode = ref(false)
const busy = ref(false)
const moveDialog = ref(false)
const moveTarget = ref(null)
const importDialog = ref(false)
const importText = ref('')
const importAlbum = ref(null)
//: 默认沿用旧行为（只登记外链），勾选后才下载到本站存储。
const importStore = ref(false)
const importing = ref(false)

//: 瀑布流专用：图片墙容器用于页面级全屏，大图浏览用 Element Plus 的 ImageViewer。
const wallRef = ref(null)
const fullscreen = ref(false)
const viewerOpen = ref(false)
const viewerIndex = ref(0)

//: 窄屏分页器要换一套排布：总数、每页条数与跳页全部收起，页码也少给几个，
//: 否则整条分页器会比视口还宽，把页面撑出横向滚动。
const narrowQuery = window.matchMedia('(max-width: 768px)')
const narrowScreen = ref(narrowQuery.matches)

function syncNarrowScreen(event) {
  narrowScreen.value = event.matches
}

//: 幻灯片：预览器自己不会自动翻页，用定时器调它暴露的 setActiveItem 往下走。
const SLIDESHOW_INTERVALS = [3, 5, 10]
const viewerRef = ref(null)
const slideshow = ref(false)
const slideshowInterval = ref(
  SLIDESHOW_INTERVALS.includes(Number(localStorage.getItem('images.slideshowInterval')))
    ? Number(localStorage.getItem('images.slideshowInterval'))
    : 5,
)
let slideshowTimer = null

//: 图片列表视图模式：grid 五列网格 / masonry 瀑布流，偏好记在本地。
const viewMode = ref(
  localStorage.getItem('images.viewMode') === 'masonry' ? 'masonry' : 'grid',
)
watch(viewMode, (value) => {
  localStorage.setItem('images.viewMode', value)
  observer?.disconnect()
  observer = null
  clearSelection()
  page.value = 1
  load(1)
})

const gridClass = computed(() =>
  viewMode.value === 'masonry'
    ? 'image-grid image-grid--masonry'
    : 'image-grid image-grid--five',
)

//: 瀑布流的列数与每张卡片的坐标都由 JS 算：CSS columns 只能整列兜底，图高低差一大
//: 各列底部就会差一整张图。这里按容器宽度决定列数，再把卡片依次塞进当前最矮的一列。
const MASONRY_TARGET_WIDTH = 300
const MASONRY_MAX_COLUMNS = 6
const gridRef = ref(null)
const gridWidth = ref(0)
//: 没有宽高信息的老数据/外链，等图真正加载出来再按自然比例回填，避免占位高度与实际不符。
const measuredRatios = ref({})
let gridObserver = null

//: 卡片间距：窄屏收紧一点，列宽不吃紧时保持 12px。
function masonryGap(width) {
  return width < 480 ? 8 : 12
}

//: 宽高比：优先用后端记录的尺寸，其次用加载后测到的实际比例，都没有先按 4:3 占位。
function itemRatio(item) {
  const width = Number(item.width)
  const height = Number(item.height)
  if (width > 0 && height > 0) return width / height
  const measured = measuredRatios.value[item.sha]
  if (measured > 0) return measured
  return 4 / 3
}

//: 单张卡片最多两列宽那么高：长截图/拼图按原始比例能有三四列高，一张就把整列拉长，
//: 各列底部差出一大截。超出部分按 cover 从上往下裁掉，点开大图仍是完整原图。
const MASONRY_MAX_HEIGHT_RATIO = 2

function cardRatio(item) {
  return Math.max(itemRatio(item), 1 / MASONRY_MAX_HEIGHT_RATIO)
}

const masonryLayout = computed(() => {
  if (viewMode.value !== 'masonry' || !items.value.length) return { cards: [], height: 0 }
  const width = gridWidth.value
  if (width <= 0) return { cards: [], height: 0 }
  const gap = masonryGap(width)
  const columns = Math.max(
    1,
    Math.min(MASONRY_MAX_COLUMNS, Math.round((width + gap) / (MASONRY_TARGET_WIDTH + gap))),
  )
  const columnWidth = (width - gap * (columns - 1)) / columns
  const heights = new Array(columns).fill(0)
  const cards = items.value.map((item) => {
    const cardHeight = columnWidth / cardRatio(item)
    let shortest = 0
    for (let index = 1; index < columns; index += 1) {
      if (heights[index] < heights[shortest] - 1) shortest = index
    }
    const card = {
      sha: item.sha,
      left: shortest * (columnWidth + gap),
      top: heights[shortest],
      width: columnWidth,
      height: cardHeight,
    }
    heights[shortest] += cardHeight + gap
    return card
  })
  return { cards, height: Math.max(...heights) - gap }
})

const masonryCards = computed(() => {
  const map = new Map()
  for (const card of masonryLayout.value.cards) map.set(card.sha, card)
  return map
})

//: 卡片绝对定位后不再撑开父容器，高度交给行内 style。
const masonryStyle = computed(() =>
  viewMode.value === 'masonry' && masonryLayout.value.cards.length
    ? { height: `${masonryLayout.value.height}px` }
    : {},
)

//: 用 left/top 而不是 transform：`.image-card` 自带 transform 过渡，混用会跟定位打架。
function cardStyle(item) {
  if (viewMode.value !== 'masonry') return {}
  const card = masonryCards.value.get(item.sha)
  if (!card) return { visibility: 'hidden' }
  return { left: `${card.left}px`, top: `${card.top}px`, width: `${card.width}px` }
}

//: 容器宽度变化（窗口缩放、进出全屏）要重排列数。
function observeGrid(element) {
  gridObserver?.disconnect()
  gridObserver = null
  if (!element) return
  gridWidth.value = element.clientWidth
  if (typeof ResizeObserver === 'undefined') return
  gridObserver = new ResizeObserver((entries) => {
    const width = entries[0]?.contentRect.width || 0
    if (width > 0 && Math.abs(width - gridWidth.value) > 0.5) gridWidth.value = width
  })
  gridObserver.observe(element)
}

watch(gridRef, (element) => observeGrid(element), { flush: 'post' })

//: 图片/视频真实尺寸出来后校正比例，只对缺少宽高信息的卡片生效。
function measureMedia(item, event) {
  if (viewMode.value !== 'masonry') return
  if (Number(item.width) > 0 && Number(item.height) > 0) return
  const element = event.target
  const width = element.naturalWidth || element.videoWidth || 0
  const height = element.naturalHeight || element.videoHeight || 0
  if (width > 0 && height > 0) measuredRatios.value[item.sha] = width / height
}

const uploadableAlbums = computed(() =>
  albums.value.filter((album) => album.permission !== 'read'),
)

const isEmpty = computed(() => !loading.value && items.value.length === 0)
const activeAlbum = computed(
  () => albums.value.find((album) => album.id === albumId.value) || null,
)
//: 系统相册收纳匿名图，不属于任何人的图库：选中它就等于全站视图，
//: 否则列表必然是空的（后端对管理员按该系统相册筛选时也会自动放大口径）。
const scopeAll = computed(
  () => allImages.value || Boolean(activeAlbum.value?.is_system),
)
//: 最后一页的页码，用于判断右箭头还能不能往后翻。
const lastPage = computed(() =>
  Math.max(1, Math.ceil(total.value / (pageSize.value || 15))),
)
const hasMore = computed(() => items.value.length < total.value)

//: 大图浏览只收图片：视频没有可缩放的预览，点击仍走详情页。
const viewerImages = computed(() => items.value.filter((item) => !item.is_video))
const viewerList = computed(() => viewerImages.value.map((item) => absolute(item.src)))
//: 只有一张图时没有下一张可翻，幻灯片控制条也不出现。
const canSlideshow = computed(() => viewerList.value.length > 1)

//: 相册筛选走 URL（?album=ID），相册页跳过来时才能直接落到对应相册。
function albumFromQuery() {
  const raw = Array.isArray(route.query.album)
    ? route.query.album[0]
    : route.query.album
  const value = Number(raw)
  return Number.isInteger(value) && value > 0 ? value : null
}

//: 页码也走 URL，这样从详情页返回时能回到之前的位置。
function pageFromQuery() {
  const raw = Array.isArray(route.query.page)
    ? route.query.page[0]
    : route.query.page
  const value = Number(raw)
  return Number.isInteger(value) && value > 0 ? value : null
}

//: 将当前页码写回 URL，第 1 页不写以免污染链接。
function syncPageToUrl() {
  const query = { ...route.query }
  if (page.value > 1) {
    query.page = String(page.value)
  } else {
    delete query.page
  }
  router.replace({ name: 'images', query })
}

async function loadAlbums() {
  if (!session.authenticated) return
  try {
    const data = await api.get('/albums')
    albums.value = data?.items || []
  } catch (error) {
    albums.value = []
  }
}

//: 请求序号：快速翻页或改每页数量时，后发的请求可能先回来，旧响应要丢弃。
let requestSeq = 0

async function load(target = page.value, append = false) {
  const seq = ++requestSeq
  if (append) loadingMore.value = true
  else loading.value = true
  try {
    const data = await api.get('/images', {
      query: {
        keyword: keyword.value,
        tag: tag.value.trim() || undefined,
        album_id: albumId.value || undefined,
        scope: scopeAll.value ? 'all' : undefined,
        page: target,
        page_size: pageSize.value,
      },
    })
    if (seq !== requestSeq) return
    const rows = data?.items || []
    items.value = append ? items.value.concat(rows) : rows
    total.value = Number(data?.total || 0)
    page.value = Number(data?.page || target)
    //: 瀑布流用滚动追加，页码不该出现在地址栏或搜索结果里。
    if (viewMode.value === 'grid') syncPageToUrl()
    nextTick(setupObserver)
  } catch (error) {
    if (seq !== requestSeq) return
    ElMessage.error(errorMessage(error, t('images.loadFailed')))
  } finally {
    if (seq === requestSeq) {
      loading.value = false
      loadingMore.value = false
    }
  }
}

//: 滚到底哨兵进入视口时追加下一页；请求序号避免与重拉互相覆盖。
function loadMore() {
  if (viewMode.value !== 'masonry' || loading.value || loadingMore.value) return
  if (!hasMore.value) return
  return load(page.value + 1, true)
}

function setupObserver() {
  observer?.disconnect()
  observer = null
  if (viewMode.value !== 'masonry' || !loadSentinel.value || !hasMore.value) return
  observer = new IntersectionObserver(
    (entries) => {
      if (entries[0]?.isIntersecting) loadMore()
    },
    { rootMargin: '300px' },
  )
  observer.observe(loadSentinel.value)
}

//: 重拉当前页；删空后自动退回上一页，避免停在空白页上。
async function reload() {
  if (viewMode.value === 'masonry') {
    if (!items.value.length) await load(1)
    return
  }
  await load(page.value)
  if (!items.value.length && page.value > 1) await load(page.value - 1)
}

//: 搜索条件变化一律回到第 1 页，否则会停在上一次的页码上。
function search() {
  clearSelection()
  return load(1)
}

//: 切换个人图库 / 全站图库，页码归零避免落在不存在的页上。
function toggleScope() {
  allImages.value = !allImages.value
  return search()
}

function changePage(target) {
  //: 批量选择只针对本页，翻页后清空可避免误操作到看不见的图片。
  clearSelection()
  load(target)
  window.scrollTo({ top: 0, behavior: 'smooth' })
}

//: 每页数量变了，原先的页码没有意义，统一回到第 1 页。
function changeSize(size) {
  clearSelection()
  pageSize.value = Number(size) || pageSize.value
  page.value = 1
  load(1)
}

//: 光标在输入框/下拉里时方向键归控件自己用（移动光标、切换选项）。
function isEditable(target) {
  if (!target || !(target instanceof HTMLElement)) return false
  const tag = target.tagName
  return (
    tag === 'INPUT' ||
    tag === 'TEXTAREA' ||
    tag === 'SELECT' ||
    target.isContentEditable
  )
}

//: Element Plus 的弹窗遮罩用 v-show 常驻 DOM（``display:none``），所以只能按
//: 可见性判断——直接查 ``.el-overlay`` 会让方向键永远被吞掉。
function overlayVisible() {
  return Array.from(document.querySelectorAll('.el-overlay')).some(
    (node) => node.getClientRects().length > 0,
  )
}

//: 左右方向键翻页，和分页器等价；到头就不再拦截，交给浏览器默认行为。
function onKeydown(event) {
  if (event.defaultPrevented || event.metaKey || event.ctrlKey || event.altKey) return
  if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return
  if (isEditable(event.target)) return
  //: 弹窗（移动/导入/确认框）打开时方向键归弹窗用。
  if (moveDialog.value || importDialog.value) return
  if (overlayVisible()) return
  if (viewMode.value === 'masonry') return
  const target = page.value + (event.key === 'ArrowRight' ? 1 : -1)
  if (target < 1 || target > lastPage.value) return
  event.preventDefault()
  changePage(target)
}

function selectAlbum(value) {
  const query = { ...route.query }
  delete query.page
  if (value) query.album = String(value)
  else delete query.album
  router.replace({ name: 'images', query })
}

watch(
  () => route.query.album,
  () => {
    const next = albumFromQuery()
    if (next === albumId.value) return
    albumId.value = next
    search()
  },
)

function openDetail(item) {
  router.push({ name: 'image-detail', params: { sha: item.sha } })
}

async function remove(item) {
  try {
    await ElMessageBox.confirm(
      t('images.deleteConfirm', { name: item.filename }),
      t('images.deleteTitle'),
      { type: 'warning' },
    )
  } catch (error) {
    return
  }
  try {
    await api.del(`/images/${item.sha}`)
    items.value = items.value.filter((row) => row.sha !== item.sha)
    total.value = Math.max(total.value - 1, 0)
    ElMessage.success(t('common.deleted'))
    //: 本页删空就回退一页，否则用户会停在空白页上。
    if (!items.value.length) await reload()
  } catch (error) {
    ElMessage.error(errorMessage(error, t('images.deleteFailed')))
  }
}

function isSelected(sha) {
  return selected.value.includes(sha)
}

function enterBatch() {
  batchMode.value = true
}

function exitBatch() {
  batchMode.value = false
  clearSelection()
}

function toggleSelect(item) {
  selected.value = isSelected(item.sha)
    ? selected.value.filter((sha) => sha !== item.sha)
    : [...selected.value, item.sha]
}

//: 多选模式下点图是选中；瀑布流里的图片直接开大图，其余情况才进详情页。
function handleMediaClick(item) {
  if (batchMode.value) {
    toggleSelect(item)
    return
  }
  if (viewMode.value === 'masonry' && !item.is_video) {
    openViewer(item)
    return
  }
  openDetail(item)
}

//: 按 sha 定位序号：视频不参与预览，不能用 items 的下标算。
function openViewer(item) {
  const index = viewerImages.value.findIndex((row) => row.sha === item.sha)
  if (index < 0) return
  viewerIndex.value = index
  viewerOpen.value = true
}

//: 手动翻页后同步序号，定时器才知道下一张是谁。
function onViewerSwitch(index) {
  viewerIndex.value = index
}

function clearSlideshowTimer() {
  if (slideshowTimer) {
    clearInterval(slideshowTimer)
    slideshowTimer = null
  }
}

//: 暂停、改间隔、重新播放都重启同一个定时器，避免叠出多条。
function armSlideshowTimer() {
  clearSlideshowTimer()
  if (!slideshow.value) return
  slideshowTimer = setInterval(() => {
    if (viewerList.value.length < 2) return
    //: setActiveItem 内部取模，最后一张之后自动回到第一张。
    viewerRef.value?.setActiveItem(viewerIndex.value + 1)
  }, slideshowInterval.value * 1000)
}

function toggleSlideshow() {
  slideshow.value = !slideshow.value
  armSlideshowTimer()
}

//: 间隔偏好记在本地，下次打开沿用。
function setSlideshowInterval(value) {
  slideshowInterval.value = Number(value)
  localStorage.setItem('images.slideshowInterval', String(slideshowInterval.value))
  armSlideshowTimer()
}

function stopSlideshow() {
  slideshow.value = false
  clearSlideshowTimer()
}

watch(viewerOpen, (open) => {
  if (!open) stopSlideshow()
})

//: 全屏元素：旧 Safari 只认 webkit 前缀的那一套，标准 API 取不到时回落。
function fullscreenElement() {
  return document.fullscreenElement || document.webkitFullscreenElement || null
}

//: 页面级全屏：让图片墙脱离工具栏与页头铺满窗口，状态以 fullscreenchange 为准。
async function toggleFullscreen() {
  const wall = wallRef.value
  if (!wall) return
  try {
    if (fullscreenElement()) {
      if (document.exitFullscreen) await document.exitFullscreen()
      else if (document.webkitExitFullscreen) document.webkitExitFullscreen()
    } else if (wall.requestFullscreen) {
      await wall.requestFullscreen()
    } else if (wall.webkitRequestFullscreen) {
      wall.webkitRequestFullscreen()
    }
  } catch (error) {
    //: 浏览器或用户取消全屏时保持原状，不额外提示。
  }
}

function onFullscreenChange() {
  fullscreen.value = fullscreenElement() === wallRef.value
  //: 全屏元素只剩图片墙，退出按钮在墙内；也顺手关掉可能残留的大图预览。
  if (!fullscreen.value) viewerOpen.value = false
}

function selectAllLoaded() {
  selected.value = items.value.map((item) => item.sha)
}

function clearSelection() {
  selected.value = []
}

async function batchUpdate(payload, message) {
  if (!selected.value.length) return
  busy.value = true
  try {
    const data = await api.patch('/images/batch', {
      json: { shas: selected.value, ...payload },
    })
    clearSelection()
    await reload()
    ElMessage.success(t('images.batchUpdated', { message, n: data?.updated || 0 }))
  } catch (error) {
    ElMessage.error(errorMessage(error, t('images.batchFailed')))
  } finally {
    busy.value = false
  }
}

function setVisibility(command) {
  //: 空值表示跟随相册，与单图编辑同口径。
  batchUpdate(
    { visibility: command === 'inherit' ? null : command },
    t('images.visibilityUpdated'),
  )
}

function setPlaza(command) {
  const value = command === 'inherit' ? null : command === 'publish'
  batchUpdate({ plaza: value }, t('images.plazaUpdated'))
}

async function moveSelected() {
  if (!moveTarget.value) {
    ElMessage.warning(t('images.moveTargetRequired'))
    return
  }
  await batchUpdate({ album_id: moveTarget.value }, t('images.movedToAlbum'))
  moveDialog.value = false
  moveTarget.value = null
}

async function batchRemove() {
  try {
    await ElMessageBox.confirm(
      t('images.batchDeleteConfirm', { n: selected.value.length }),
      t('images.batchDeleteTitle'),
      { type: 'warning', confirmButtonText: t('common.delete') },
    )
  } catch (error) {
    return
  }
  busy.value = true
  try {
    const data = await api.post('/images/batch/delete', {
      json: { shas: selected.value },
    })
    const removed = new Set(selected.value)
    items.value = items.value.filter((item) => !removed.has(item.sha))
    total.value = Math.max(total.value - (data?.deleted || removed.size), 0)
    clearSelection()
    ElMessage.success(t('images.batchDeleted', { n: data?.deleted || 0 }))
    if (!items.value.length) await reload()
  } catch (error) {
    ElMessage.error(errorMessage(error, t('images.batchDeleteFailed')))
  } finally {
    busy.value = false
  }
}

function openImport() {
  importText.value = ''
  importAlbum.value = null
  importStore.value = false
  importDialog.value = true
}

async function runImport() {
  const links = [
    ...new Set(
      importText.value
        .split(/[\s,]+/)
        .map((line) => line.trim())
        .filter(Boolean),
    ),
  ]
  if (!links.length) {
    ElMessage.warning(t('images.pasteRequired'))
    return
  }
  importing.value = true
  try {
    const data = await api.post('/images/import', {
      json: {
        items: links,
        album_id: importAlbum.value || undefined,
        store: importStore.value || undefined,
      },
    })
    const imported = data?.imported?.length || 0
    const failed = data?.failed || []
    if (imported) {
      ElMessage.success(t('images.imported', { n: imported }))
      importDialog.value = false
      await search()
    }
    if (failed.length) {
      const detail = failed
        .slice(0, 3)
        .map((item) => t('images.importItemError', item))
        .join(t('common.listSeparator'))
      ElMessage.warning(t('images.importFailedCount', { n: failed.length, detail }))
    }
    if (!imported && !failed.length) ElMessage.info(t('images.nothingToImport'))
  } catch (error) {
    ElMessage.error(errorMessage(error, t('images.importFailed')))
  } finally {
    importing.value = false
  }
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

//: 卡片取址：瀑布流列宽约 300px，是五列网格（约 190px）的一倍半，后端的
//: 400px 缩略图在 2x 屏上被放大后发虚，所以瀑布流直接吃原图；网格继续用缩略图。
//: 视频封面只能来自后端的视频截帧参数（item.thumb），两种视图都优先用它，没有则回退 video。
function cardSrc(item) {
  return viewMode.value === 'masonry' ? item.src : item.thumb || item.src
}

//: 无后端封面时用媒体片段跳到 0.1 秒，让浏览器把首帧渲染成卡片封面。
function videoPreviewSrc(item) {
  return `${item.src}#t=0.1`
}

//: 瀑布流下卡片高度是提前算好写死的，图片必须按同一比例撑开才不会互相压住。
function mediaStyle(item) {
  if (viewMode.value !== 'masonry') return {}
  return { aspectRatio: String(cardRatio(item)) }
}

onMounted(async () => {
  window.addEventListener('keydown', onKeydown)
  //: 两套事件都监听：旧 Safari 只发 webkitfullscreenchange。
  document.addEventListener('fullscreenchange', onFullscreenChange)
  document.addEventListener('webkitfullscreenchange', onFullscreenChange)
  //: 旧 Safari 的 MediaQueryList 只有 addListener。
  if (narrowQuery.addEventListener) narrowQuery.addEventListener('change', syncNarrowScreen)
  else narrowQuery.addListener(syncNarrowScreen)
  albumId.value = albumFromQuery()
  const queryPage = pageFromQuery()
  if (queryPage) page.value = queryPage
  await loadAlbums()
  await load(viewMode.value === 'masonry' ? 1 : page.value)
})

onBeforeUnmount(() => {
  gridObserver?.disconnect()
  gridObserver = null
  window.removeEventListener('keydown', onKeydown)
  document.removeEventListener('fullscreenchange', onFullscreenChange)
  document.removeEventListener('webkitfullscreenchange', onFullscreenChange)
  if (narrowQuery.removeEventListener) narrowQuery.removeEventListener('change', syncNarrowScreen)
  else narrowQuery.removeListener(syncNarrowScreen)
  observer?.disconnect()
  clearSlideshowTimer()
})
</script>

<template>
  <div class="page">
    <div class="toolbar toolbar--filters">
      <!--: 上传与导入合成一个按钮组，少占一个间距。 -->
      <el-button-group class="toolbar__group">
        <el-button type="primary" @click="router.push({ name: 'upload' })">
          <el-icon><UploadFilled /></el-icon>
          <span>{{ t('common.upload') }}</span>
        </el-button>
        <el-button v-if="session.authenticated" @click="openImport">
          <el-icon><Link /></el-icon>
          <span>{{ t('images.import') }}</span>
        </el-button>
      </el-button-group>
      <el-button v-if="session.authenticated && !batchMode" @click="enterBatch">
        {{ t('images.batch') }}
      </el-button>
      <el-select
        v-if="session.authenticated"
        :model-value="albumId"
        class="toolbar__search toolbar__search--album"
        :placeholder="t('images.allAlbums')"
        clearable
        @update:model-value="selectAlbum"
      >
        <el-option
          v-for="album in albums"
          :key="album.id"
          :label="albumName(album)"
          :value="album.id"
        />
      </el-select>
      <el-tag v-if="activeAlbum" size="small" closable @close="selectAlbum(null)">
        {{ albumName(activeAlbum) }}
      </el-tag>
      <el-tag
        v-if="scopeAll"
        size="small"
        type="warning"
        effect="plain"
        :title="t('images.scopeAllTitle')"
      >
        {{ t('images.scopeAll') }}
      </el-tag>
      <el-input
        v-model="tag"
        class="toolbar__search toolbar__search--narrow"
        :placeholder="t('images.tagFilter')"
        clearable
        @keyup.enter="search()"
        @clear="search()"
      />
      <el-input
        v-model="keyword"
        class="toolbar__search"
        :placeholder="t('images.searchPlaceholder')"
        clearable
        @keyup.enter="search()"
        @clear="search()"
      >
        <template #prefix>
          <el-icon><Search /></el-icon>
        </template>
      </el-input>
      <el-button @click="search()">{{ t('common.search') }}</el-button>
      <el-button
        v-if="session.isAdmin && !activeAlbum?.is_system"
        :type="scopeAll ? 'primary' : ''"
        plain
        @click="toggleScope"
      >
        {{ scopeAll ? t('images.showMine') : t('images.showAll') }}
      </el-button>
      <!--: 视图切换与全屏是一组搭配，固定贴在一起靠右。 -->
      <div class="toolbar__views">
        <el-radio-group v-model="viewMode" size="small">
          <el-radio-button value="grid" :title="t('images.viewGrid')">
            <el-icon><Grid /></el-icon>
          </el-radio-button>
          <el-radio-button value="masonry" :title="t('images.viewMasonry')">
            <el-icon><Menu /></el-icon>
          </el-radio-button>
        </el-radio-group>
        <el-button
          v-if="viewMode === 'masonry' && items.length"
          :title="t('images.fullscreen')"
          @click="toggleFullscreen"
        >
          <el-icon><FullScreen /></el-icon>
        </el-button>
      </div>
    </div>

    <div v-if="batchMode" class="bulk-bar">
      <span class="bulk-bar__count">
        {{ t('images.selectedCount', { n: selected.length }) }}
      </span>
      <el-button size="small" text @click="selectAllLoaded">
        {{ t(viewMode === 'masonry' ? 'images.selectLoaded' : 'images.selectPage') }}
      </el-button>
      <el-button size="small" text :disabled="!selected.length" @click="clearSelection">
        {{ t('common.clear') }}
      </el-button>
      <el-divider direction="vertical" />
      <el-button
        size="small"
        :disabled="!selected.length"
        :loading="busy"
        @click="moveDialog = true"
      >
        {{ t('images.moveTitle') }}
      </el-button>
      <el-dropdown :disabled="!selected.length" @command="setVisibility">
        <el-button size="small" :disabled="!selected.length" :loading="busy">
          {{ t('images.visibility') }}
          <el-icon><ArrowDown /></el-icon>
        </el-button>
        <template #dropdown>
          <el-dropdown-menu>
            <el-dropdown-item command="public">{{ t('images.public') }}</el-dropdown-item>
            <el-dropdown-item command="private">{{ t('images.private') }}</el-dropdown-item>
            <el-dropdown-item command="inherit">
              {{ t('images.followAlbum') }}
            </el-dropdown-item>
          </el-dropdown-menu>
        </template>
      </el-dropdown>
      <el-dropdown v-if="site.plazaEnabled" :disabled="!selected.length" @command="setPlaza">
        <el-button size="small" :disabled="!selected.length" :loading="busy">
          {{ t('nav.plaza') }}
          <el-icon><ArrowDown /></el-icon>
        </el-button>
        <template #dropdown>
          <el-dropdown-menu>
            <el-dropdown-item command="publish">{{ t('images.publish') }}</el-dropdown-item>
            <el-dropdown-item command="unpublish">
              {{ t('images.unpublish') }}
            </el-dropdown-item>
            <el-dropdown-item command="inherit">
              {{ t('images.followAlbum') }}
            </el-dropdown-item>
          </el-dropdown-menu>
        </template>
      </el-dropdown>
      <el-button
        size="small"
        type="danger"
        :disabled="!selected.length"
        :loading="busy"
        @click="batchRemove"
      >
        {{ t('common.delete') }}
      </el-button>
      <el-button size="small" text class="bulk-bar__exit" @click="exitBatch">
        {{ t('images.exitBulk') }}
      </el-button>
    </div>

    <!--: 骨架屏固定用五列网格：瀑布流容器是被绝对定位子元素撑不开的空壳。 -->
    <div v-if="loading && !items.length" class="image-grid image-grid--five">
      <div v-for="n in 15" :key="n" class="image-skeleton">
        <el-skeleton animated>
          <template #template>
            <el-skeleton-item
              variant="image"
              style="width: 100%; aspect-ratio: 4 / 3; border-radius: 12px"
            />
            <div style="padding-top: 10px; display: flex; flex-direction: column; gap: 6px">
              <el-skeleton-item variant="text" style="width: 68%" />
              <el-skeleton-item variant="text" style="width: 38%" />
            </div>
          </template>
        </el-skeleton>
      </div>
    </div>

    <el-empty
      v-else-if="isEmpty"
      :description="albumId ? t('images.emptyAlbum') : t('images.empty')"
    >
      <el-button type="primary" @click="router.push({ name: 'upload' })">
        {{ t('images.goUpload') }}
      </el-button>
    </el-empty>

    <!--: 图片墙独立成一层：瀑布流可直接把它送进浏览器全屏，图墙铺满窗口。 -->
    <div
      v-else
      ref="wallRef"
      class="image-wall"
      :class="{ 'image-wall--fullscreen': fullscreen }"
    >
      <button
        v-if="fullscreen"
        class="image-wall__exit"
        type="button"
        :title="t('images.exitFullscreen')"
        @click="toggleFullscreen"
      >
        <el-icon><Close /></el-icon>
      </button>

      <div ref="gridRef" :class="gridClass" :style="masonryStyle">
        <div
          v-for="item in items"
          :key="item.sha"
          class="image-card"
          :class="{ 'is-selected': isSelected(item.sha) }"
          :style="cardStyle(item)"
        >
          <el-checkbox
            v-if="session.authenticated && batchMode"
            class="image-card__check"
            :model-value="isSelected(item.sha)"
            @change="toggleSelect(item)"
            @click.stop
          />
          <div
            class="image-card__media"
            :style="mediaStyle(item)"
            @click="handleMediaClick(item)"
          >
            <img
              v-if="!item.is_video || item.thumb"
              :src="item.is_video ? item.thumb : cardSrc(item)"
              :alt="item.title || item.filename"
              loading="lazy"
              decoding="async"
              @load="measureMedia(item, $event)"
            />
            <video
              v-else
              :src="videoPreviewSrc(item)"
              muted
              playsinline
              preload="metadata"
              @loadedmetadata="measureMedia(item, $event)"
            />
            <span v-if="item.is_video" class="image-card__play" aria-hidden="true" />
            <!--: 瀑布流纯展示，不挂悬停操作按钮；点图片直接开大图。 -->
            <div v-if="!batchMode && viewMode === 'grid'" class="image-card__overlay" @click.stop>
              <el-button circle :title="t('common.copyLink')" @click="copy(absolute(item.src))">
                <el-icon><CopyDocument /></el-icon>
              </el-button>
              <el-button circle :title="t('common.viewDetail')" @click="openDetail(item)">
                <el-icon><View /></el-icon>
              </el-button>
              <el-button
                v-if="session.authenticated"
                circle
                :title="t('common.delete')"
                @click="remove(item)"
              >
                <el-icon><Delete /></el-icon>
              </el-button>
            </div>
          </div>
          <!--: 瀑布流只留图片：文件名、相册与标签等元数据只在网格里显示。 -->
          <div v-if="viewMode === 'grid'" class="image-card__meta">
            <div class="image-card__name">{{ item.title || item.filename }}</div>
            <div class="image-card__sub">
              <el-tag v-if="item.is_video" size="small" type="warning" effect="plain">
                {{ t('common.video') }}
              </el-tag>
              <el-tag v-if="item.external" size="small" type="info" effect="plain">
                {{ t('images.external') }}
              </el-tag>
              <el-tag v-if="item.album" size="small" effect="plain">
                {{ albumName(item.album) }}
              </el-tag>
              <el-tag
                v-if="item.visibility"
                size="small"
                type="warning"
                effect="plain"
              >
                {{ item.visibility }}
              </el-tag>
              <el-tag
                v-for="name in (item.tags || []).slice(0, 2)"
                :key="name"
                size="small"
                type="success"
                effect="plain"
              >
                {{ name }}
              </el-tag>
              <span v-if="(item.tags || []).length > 2" class="image-card__more">
                +{{ item.tags.length - 2 }}
              </span>
            </div>
          </div>
        </div>
      </div>

      <div
        v-if="viewMode === 'masonry' && items.length"
        ref="loadSentinel"
        class="load-more-sentinel"
      >
        <span v-if="loadingMore">{{ t('common.loading') }}</span>
        <span v-else-if="!hasMore">{{ t('images.noMore') }}</span>
      </div>

      <!--: 预览层留在图片墙里，页面全屏时大图才不会被 fullscreen 元素挡在外面。 -->
      <el-image-viewer
        v-if="viewerOpen"
        ref="viewerRef"
        :url-list="viewerList"
        :initial-index="viewerIndex"
        hide-on-click-modal
        @switch="onViewerSwitch"
        @close="viewerOpen = false"
      />

      <!--: 幻灯片控制条：播放/暂停 + 间隔，间隔偏好记在本地。 -->
      <div v-if="viewerOpen && canSlideshow" class="slideshow-bar" @click.stop>
        <el-button
          class="slideshow-bar__toggle"
          circle
          :title="t(slideshow ? 'images.slideshowPause' : 'images.slideshowPlay')"
          @click="toggleSlideshow"
        >
          <el-icon>
            <VideoPause v-if="slideshow" />
            <VideoPlay v-else />
          </el-icon>
        </el-button>
        <el-radio-group
          :model-value="slideshowInterval"
          size="small"
          @update:model-value="setSlideshowInterval"
        >
          <el-radio-button v-for="value in SLIDESHOW_INTERVALS" :key="value" :value="value">
            {{ t('images.slideshowSeconds', { n: value }) }}
          </el-radio-button>
        </el-radio-group>
      </div>
    </div>

    <div v-if="viewMode === 'grid' && total" class="image-pager">
      <el-pagination
        :current-page="page"
        :page-size="pageSize"
        :page-sizes="PAGE_SIZE_OPTIONS"
        :small="narrowScreen"
        :pager-count="narrowScreen ? 5 : 7"
        :total="total"
        :layout="
          narrowScreen ? 'prev, pager, next' : 'total, sizes, prev, pager, next, jumper'
        "
        background
        @current-change="changePage"
        @size-change="changeSize"
      />
      <span class="image-pager__hint">{{ t('images.pagerHint') }}</span>
    </div>

    <el-dialog v-model="moveDialog" :title="t('images.moveTitle')" width="420px">
      <el-select
        v-model="moveTarget"
        :placeholder="t('images.chooseAlbum')"
        style="width: 100%"
      >
        <el-option
          v-for="album in uploadableAlbums"
          :key="album.id"
          :label="albumName(album)"
          :value="album.id"
        />
      </el-select>
      <p class="hint">{{ t('images.moveHint') }}</p>
      <template #footer>
        <el-button @click="moveDialog = false">{{ t('common.cancel') }}</el-button>
        <el-button type="primary" :loading="busy" @click="moveSelected">
          {{ t('images.move') }}
        </el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="importDialog" :title="t('images.importTitle')" width="560px">
      <el-form label-position="top">
        <el-form-item :label="t('images.importLabel')">
          <el-input
            v-model="importText"
            type="textarea"
            :rows="6"
            placeholder="https://example.com/a.png"
          />
        </el-form-item>
        <el-form-item :label="t('images.importModeLabel')">
          <el-radio-group v-model="importStore">
            <el-radio :value="false">{{ t('images.importModeLink') }}</el-radio>
            <el-radio :value="true">{{ t('images.importModeDownload') }}</el-radio>
          </el-radio-group>
        </el-form-item>
        <el-form-item :label="t('images.importAlbumLabel')">
          <el-select
            v-model="importAlbum"
            :placeholder="t('images.importDefaultAlbum')"
            clearable
            style="width: 100%"
          >
            <el-option
              v-for="album in uploadableAlbums"
              :key="album.id"
              :label="albumName(album)"
              :value="album.id"
            />
          </el-select>
        </el-form-item>
      </el-form>
      <p class="hint">
        {{ t(importStore ? 'images.importStoreHint' : 'images.importHint') }}
      </p>
      <template #footer>
        <el-button @click="importDialog = false">{{ t('common.cancel') }}</el-button>
        <el-button type="primary" :loading="importing" @click="runImport">
          {{ t('images.import') }}
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>
