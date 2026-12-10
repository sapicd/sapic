<script setup>
import { computed, inject, onUnmounted, ref, watch } from 'vue'

import HookDataTable from './HookDataTable.vue'
import NodeField from './NodeField.vue'
import { iconOf } from './icons'
import { nodeText } from './text'

const FIELD_TYPES = new Set([
  'input',
  'number',
  'password',
  'textarea',
  'switch',
  'select',
  'radio',
])

const BUTTON_TYPES = {
  default: '',
  primary: 'primary',
  success: 'success',
  warn: 'warning',
  danger: 'danger',
}
const TAG_TYPES = {
  info: 'info',
  notice: 'info',
  success: 'success',
  warn: 'warning',
  error: 'danger',
}
const ALERT_TYPES = {
  info: 'info',
  notice: 'info',
  success: 'success',
  warn: 'warning',
  error: 'error',
}
const SIZES = { small: 'small', normal: 'default', large: 'large' }

const props = defineProps({
  node: { type: Object, required: true },
})

const runtime = inject('hookRuntime')

const isField = computed(() => FIELD_TYPES.has(props.node.type))
const buttonType = computed(() => BUTTON_TYPES[props.node.variant] ?? '')
const tagType = computed(() => TAG_TYPES[props.node.level] ?? 'info')
const alertType = computed(() => ALERT_TYPES[props.node.level] ?? 'info')
const size = computed(() => SIZES[props.node.size])
const icon = computed(() => iconOf(props.node.icon))
const textClass = computed(() => ({
  'node-text': true,
  'is-muted': Boolean(props.node.muted),
}))

function px(value) {
  if (value === undefined || value === null || value === '') return undefined
  if (typeof value === 'number') return `${value}px`
  //: 清洗层把 ``width``/``height`` 统一成字符串（``28`` 变 ``"28"``），不带单位的
  //: 数字在浏览器里是无效值，整条样式会被丢掉——徽章图于是按原始尺寸铺满页脚。
  return /^\d+(?:\.\d+)?$/.test(value) ? `${value}px` : value
}

async function onButton() {
  if (props.node.disabled) return
  if (props.node.action) {
    await runtime.runAction(props.node.action, {
      withForm: props.node.with_form,
      confirm: props.node.confirm,
    })
  } else if (props.node.refresh) {
    await runtime.refresh()
  }
}

async function onDropdownCommand(item) {
  if (!item?.action) return
  await runtime.runAction(item.action, {
    withForm: item.with_form,
    confirm: item.confirm,
  })
}

async function onRowAction(action) {
  await runtime.runAction(action.action, {
    withForm: true,
    confirm: action.confirm,
  })
}

//: ``preview_src``：文案只是触发点，点击在光箱里看原图，图片本身不进页面
//: （页脚放收款码这类场景，缩略图会把布局挤变形）。同时给了 href 也只弹图。
const viewerSrc = ref('')

//: 光箱是 teleport 到 body 的，节点树里的类名到不了它身上；用一个 body 标记类
//: 给样式表一个作用域，把这预览的图片限成码片大小（原图常是上千像素的方图）。
const VIEWER_OPEN_CLASS = 'hook-viewer-open'

function onLink(event) {
  if (!props.node.preview_src) return
  event.preventDefault()
  viewerSrc.value = props.node.preview_src
}

function closeViewer() {
  viewerSrc.value = ''
}

watch(viewerSrc, (src) => {
  document.body.classList.toggle(VIEWER_OPEN_CLASS, Boolean(src))
})

onUnmounted(() => {
  document.body.classList.remove(VIEWER_OPEN_CLASS)
})
</script>

<template>
  <!-- 容器 -->
  <fieldset v-if="node.type === 'fieldset'" class="node-fieldset">
    <legend v-if="node.legend || node.status">
      <span v-if="node.legend">{{ nodeText(node, 'legend') }}</span>
      <el-tag v-if="node.status" size="small" type="success" effect="plain">
        {{ node.status }}
      </el-tag>
    </legend>
    <NodeRenderer
      v-for="(child, index) in node.children"
      :key="child.id || index"
      :node="child"
    />
  </fieldset>

  <el-row v-else-if="node.type === 'row'" :gutter="node.gap || 12">
    <NodeRenderer
      v-for="(child, index) in node.children"
      :key="child.id || index"
      :node="child"
    />
  </el-row>

  <!-- 钩子面板声明的列宽在窄屏退化为整行，否则两列表单会被挤成半宽。 -->
  <el-col v-else-if="node.type === 'col'" :span="node.span || 12" :xs="24">
    <NodeRenderer
      v-for="(child, index) in node.children"
      :key="child.id || index"
      :node="child"
    />
  </el-col>

  <div v-else-if="node.type === 'group'" class="node-group">
    <div v-if="node.title" class="node-group__title">{{ nodeText(node, 'title') }}</div>
    <NodeRenderer
      v-for="(child, index) in node.children"
      :key="child.id || index"
      :node="child"
    />
  </div>

  <!-- 贴边悬浮：收起是竖排文字，hover/聚焦向右展开面板 -->
  <div v-else-if="node.type === 'dock'" class="node-dock">
    <div class="node-dock__handle" tabindex="0" role="button">
      <el-icon v-if="icon"><component :is="icon" /></el-icon>
      <span class="node-dock__text">{{ nodeText(node) }}</span>
    </div>
    <div class="node-dock__panel">
      <NodeRenderer
        v-for="(child, index) in node.children"
        :key="child.id || index"
        :node="child"
      />
    </div>
  </div>

  <el-tabs v-else-if="node.type === 'tabs'">
    <el-tab-pane
      v-for="(child, index) in node.children"
      :key="child.id || index"
      :label="child.label || ''"
      :name="String(child.id || index)"
    >
      <NodeRenderer
        v-for="(grand, position) in child.children"
        :key="grand.id || position"
        :node="grand"
      />
    </el-tab-pane>
  </el-tabs>

  <el-collapse v-else-if="node.type === 'collapse'">
    <el-collapse-item
      v-for="(child, index) in node.children"
      :key="child.id || index"
      :title="child.title || ''"
      :name="String(child.id || index)"
    >
      <NodeRenderer
        v-for="(grand, position) in child.children"
        :key="grand.id || position"
        :node="grand"
      />
    </el-collapse-item>
  </el-collapse>

  <!-- 展示 -->
  <p v-else-if="node.type === 'text'" :class="textClass">{{ nodeText(node) }}</p>

  <el-alert
    v-else-if="node.type === 'alert'"
    class="node-alert"
    :type="alertType"
    :title="nodeText(node, 'title') || nodeText(node)"
    :description="node.title || node.title_key ? nodeText(node) : undefined"
    :closable="Boolean(node.closable)"
    show-icon
  />

  <div v-else-if="node.type === 'badge'" class="node-badge">
    <el-tag :type="tagType" size="small" :effect="node.dot ? 'plain' : 'light'">
      {{ nodeText(node) }}
    </el-tag>
  </div>

  <!-- 图片：带 href 时整块可点外跳，preview 另走光箱，否则只是展示 -->
  <component
    :is="node.href ? 'a' : 'div'"
    v-else-if="node.type === 'image'"
    class="node-image-wrap"
    :href="node.href || undefined"
    :target="node.href ? '_blank' : undefined"
    rel="noopener noreferrer"
  >
    <el-image
      class="node-image"
      :class="{ 'is-previewable': node.preview, 'is-auto': !node.width }"
      :src="node.src"
      :alt="node.alt || ''"
      :fit="node.fit || 'contain'"
      :style="{ width: px(node.width), height: px(node.height), maxWidth: '100%' }"
      :preview-src-list="node.preview ? [node.src] : []"
      :hide-on-click-modal="true"
      preview-teleported
    />
  </component>

  <pre v-else-if="node.type === 'code'" class="node-code"><code>{{ nodeText(node) }}</code></pre>

  <el-divider v-else-if="node.type === 'divider'">{{ nodeText(node, 'label') }}</el-divider>

  <HookDataTable v-else-if="node.type === 'table'" :node="node" />

  <div v-else-if="node.type === 'list'" class="node-list">
    <NodeRenderer
      v-for="(child, index) in node.children"
      :key="child.id || index"
      :node="child"
    />
    <el-empty
      v-if="!node.children?.length"
      :description="nodeText(node, 'empty') || '暂无内容'"
      :image-size="60"
    />
  </div>

  <div v-else-if="node.type === 'list_item'" class="node-list-item">
    <div class="node-list-item__body">
      <div class="node-list-item__title">{{ nodeText(node, 'title') }}</div>
      <div v-if="node.description" class="node-list-item__desc">
        {{ nodeText(node, 'description') }}
      </div>
    </div>
    <div class="node-list-item__actions">
      <el-button
        v-for="(action, index) in node.row_actions || []"
        :key="index"
        link
        :type="action.danger ? 'danger' : 'primary'"
        @click="onRowAction(action)"
      >
        {{ action.text }}
      </el-button>
    </div>
  </div>

  <!-- 输入 -->
  <NodeField v-else-if="isField" :node="node" />

  <!-- 交互 -->
  <el-button
    v-else-if="node.type === 'button' || node.type === 'dropdown_item'"
    class="node-button"
    :type="buttonType"
    :size="size"
    :icon="icon"
    :disabled="node.disabled"
    :title="node.disabled_reason"
    @click="onButton"
  >
    {{ nodeText(node) }}
  </el-button>

  <el-link
    v-else-if="node.type === 'link'"
    class="node-link"
    :class="{ 'is-previewable': node.preview_src }"
    :type="node.variant && node.variant !== 'default' ? buttonType : 'primary'"
    underline="never"
    :href="node.preview_src ? undefined : node.href"
    :target="node.target === 'blank' ? '_blank' : '_self'"
    rel="noopener noreferrer"
    @click="onLink"
  >
    <el-icon v-if="icon"><component :is="icon" /></el-icon>
    {{ nodeText(node) }}
  </el-link>

  <el-dropdown v-else-if="node.type === 'dropdown'" @command="onDropdownCommand">
    <el-button :type="buttonType" :size="size" :icon="icon">
      {{ nodeText(node) }}
      <el-icon class="el-icon--right"><ArrowDown /></el-icon>
    </el-button>
    <template #dropdown>
      <el-dropdown-menu>
        <el-dropdown-item
          v-for="(child, index) in node.children"
          :key="index"
          :command="child"
          :disabled="child.disabled"
          :divided="child.danger"
        >
          {{ nodeText(child) }}
        </el-dropdown-item>
      </el-dropdown-menu>
    </template>
  </el-dropdown>

  <!-- 文案触发的原图预览：懒得让每个可点文案自带一份 image 节点 -->
  <el-image-viewer
    v-if="viewerSrc"
    :url-list="[viewerSrc]"
    teleported
    hide-on-click-modal
    @close="closeViewer"
  />
</template>
