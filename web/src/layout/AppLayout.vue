<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import HookSlot from '@/components/hook/HookSlot.vue'
import LocaleSwitcher from '@/components/LocaleSwitcher.vue'
import RichText from '@/components/RichText.vue'
import { t } from '@/i18n'
import { useSessionStore } from '@/stores/session'
import { useSiteStore } from '@/stores/site'

const route = useRoute()
const router = useRouter()
const session = useSessionStore()
const site = useSiteStore()

const year = new Date().getFullYear()
const stuck = ref(false)
const mobile = ref(false)
//: 窄屏导航抽屉：桌面端导航常驻，移动端收进这个抽屉。
const navOpen = ref(false)
//: 公告关闭状态按内容记录在 localStorage：同一内容不再弹出，后台改了公告才重新显示。
const ANNOUNCEMENT_DISMISSED_KEY = 'site.announcement.dismissed'

function readDismissedAnnouncement() {
  try {
    return localStorage.getItem(ANNOUNCEMENT_DISMISSED_KEY) || ''
  } catch (error) {
    return ''
  }
}

const announcementVisible = ref(
  Boolean(site.announcement) && readDismissedAnnouncement() !== site.announcement,
)

function dismissAnnouncement() {
  try {
    localStorage.setItem(ANNOUNCEMENT_DISMISSED_KEY, site.announcement)
  } catch (error) {
    //: 隐私模式下写不进去时只在本次页面隐藏。
  }
  announcementVisible.value = false
}

watch(
  () => site.announcement,
  (text) => {
    announcementVisible.value = Boolean(text) && readDismissedAnnouncement() !== text
  },
)

let viewport = null

const backgroundImage = computed(() => {
  //: 个人背景优先于站点背景；透明度用 ?? 而非 ||，0 是合法的「完全透明」。
  const personal = mobile.value
    ? session.settings.bg_image_mobile || session.settings.bg_image
    : session.settings.bg_image
  return personal || (mobile.value && site.backgroundMobile) || site.background || ''
})

const backgroundStyle = computed(() => {
  const opacity = session.settings.bg_opacity ?? site.backgroundOpacity
  return {
    //: 没配背景（个人与站点都没有）就什么都不铺，页面用 body 的底色。
    backgroundImage: backgroundImage.value ? `url("${backgroundImage.value}")` : 'none',
    '--app-overlay': String(opacity),
  }
})

const menus = computed(() => {
  const items = [{ name: 'upload', label: t('nav.home'), icon: 'HomeFilled' }]
  if (site.plazaEnabled) {
    items.push({ name: 'plaza', label: t('nav.plaza'), icon: 'Grid' })
  }
  if (session.authenticated) {
    items.push({ name: 'images', label: t('nav.images'), icon: 'Picture' })
    items.push({ name: 'albums', label: t('nav.albums'), icon: 'FolderOpened' })
    items.push({ name: 'settings', label: t('nav.settings'), icon: 'Setting' })
  }
  return items
})

const activeName = computed(() => {
  if (route.name === 'image-detail') return 'images'
  return String(route.name || '')
})

//: 后台统一从这一个入口进，具体页面由 AdminLayout 的侧栏切换。
const adminActive = computed(() => route.path.startsWith('/admin'))

const initial = computed(() => (session.displayName || '?').slice(0, 1).toUpperCase())

function onScroll() {
  stuck.value = window.scrollY > 8
}

function onViewportChange(event) {
  mobile.value = event.matches
}

onMounted(() => {
  onScroll()
  window.addEventListener('scroll', onScroll, { passive: true })
  viewport = window.matchMedia('(max-width: 768px)')
  mobile.value = viewport.matches
  viewport.addEventListener('change', onViewportChange)
})

onUnmounted(() => {
  window.removeEventListener('scroll', onScroll)
  viewport?.removeEventListener('change', onViewportChange)
})

function goPage(name) {
  navOpen.value = false
  router.push({ name })
}

async function onCommand(command) {
  navOpen.value = false
  if (command === 'logout') {
    await session.logout()
    ElMessage.success(t('nav.logoutSuccess'))
    router.push({ name: 'login' })
    return
  }
  router.push({ name: command })
}
</script>

<template>
  <div class="app">
    <div class="app-bg" :class="{ 'app-bg--plain': !backgroundImage }" :style="backgroundStyle"></div>

    <header class="app-header" :class="{ 'is-stuck': stuck }">
      <div class="app-header__inner">
        <router-link :to="{ name: 'upload' }" class="app-brand">
          <img class="app-brand__logo" :src="site.logoUrl" :alt="site.name" />
        </router-link>

        <div class="app-header__right">
          <nav class="app-nav">
            <router-link
              v-for="item in menus"
              :key="item.name"
              :to="{ name: item.name }"
              class="app-nav__item"
              :class="{ 'is-active': activeName === item.name }"
            >
              <el-icon><component :is="item.icon" /></el-icon>
              <span>{{ item.label }}</span>
            </router-link>

            <router-link
              v-if="session.isAdmin"
              :to="{ name: 'admin-overview' }"
              class="app-nav__item"
              :class="{ 'is-active': adminActive }"
            >
              <el-icon><Tools /></el-icon>
              <span>{{ t('nav.admin') }}</span>
            </router-link>
          </nav>

          <LocaleSwitcher />

          <div class="app-user">
            <el-dropdown v-if="session.authenticated" trigger="click" @command="onCommand">
              <span class="app-user__name">
                <el-avatar
                  class="app-user__avatar"
                  :size="26"
                  :src="session.user?.avatar || undefined"
                >
                  {{ initial }}
                </el-avatar>
                {{ session.displayName }}
                <el-icon><ArrowDown /></el-icon>
              </span>
              <template #dropdown>
                <el-dropdown-menu>
                  <el-dropdown-item command="logout">
                    {{ t('nav.logout') }}
                  </el-dropdown-item>
                </el-dropdown-menu>
              </template>
            </el-dropdown>
            <template v-else>
              <router-link class="app-nav__item" :to="{ name: 'login' }">
                <el-icon><Key /></el-icon>
                <span>{{ t('nav.login') }}</span>
              </router-link>
              <router-link
                v-if="site.allowRegister"
                class="app-nav__item"
                :to="{ name: 'register' }"
              >
                <el-icon><User /></el-icon>
                <span>{{ t('nav.register') }}</span>
              </router-link>
            </template>
          </div>

          <button
            class="app-header__toggle"
            type="button"
            :aria-label="t('nav.openMenu')"
            @click="navOpen = true"
          >
            <el-icon><Menu /></el-icon>
          </button>
        </div>
      </div>
    </header>

    <div v-if="site.announcement && announcementVisible" class="app-announcement">
      <el-alert
        type="info"
        show-icon
        :closable="true"
        @close="dismissAnnouncement"
      >
        <template #title>
          <RichText :text="site.announcement" />
        </template>
      </el-alert>
    </div>

    <main class="app-main">
      <slot />
    </main>

    <footer class="app-footer">
      <HookSlot slot="nav" />
      <p class="app-footer__copy">
        <a v-if="site.icp" href="https://beian.miit.gov.cn/" target="_blank" rel="noopener">
          {{ site.icp }}
        </a>
        Copyright &copy; {{ year }} {{ site.footer }} Powered by
        <a
          href="https://github.com/sapicd/sapic"
          target="_blank"
          rel="noopener"
          :title="site.version ? `Version ${site.version}` : undefined"
          >sapic</a
        >
      </p>
    </footer>

    <el-drawer v-model="navOpen" :title="t('nav.menu')" direction="rtl" size="252px">
      <div v-if="session.authenticated" class="app-nav-drawer__user">
        <el-avatar
          class="app-user__avatar"
          :size="34"
          :src="session.user?.avatar || undefined"
        >
          {{ initial }}
        </el-avatar>
        <span class="app-nav-drawer__name">{{ session.displayName }}</span>
      </div>

      <nav class="app-nav-drawer__menu">
        <router-link
          v-for="item in menus"
          :key="item.name"
          :to="{ name: item.name }"
          class="app-nav__item"
          :class="{ 'is-active': activeName === item.name }"
          @click="navOpen = false"
        >
          <el-icon><component :is="item.icon" /></el-icon>
          <span>{{ item.label }}</span>
        </router-link>

        <router-link
          v-if="session.isAdmin"
          :to="{ name: 'admin-overview' }"
          class="app-nav__item"
          :class="{ 'is-active': adminActive }"
          @click="navOpen = false"
        >
          <el-icon><Tools /></el-icon>
          <span>{{ t('nav.admin') }}</span>
        </router-link>
      </nav>

      <div class="app-nav-drawer__foot">
        <el-button
          v-if="session.authenticated"
          class="app-nav-drawer__action"
          @click="onCommand('logout')"
        >
          {{ t('nav.logout') }}
        </el-button>
        <template v-else>
          <el-button
            type="primary"
            class="app-nav-drawer__action"
            @click="goPage('login')"
          >
            {{ t('nav.login') }}
          </el-button>
          <el-button
            v-if="site.allowRegister"
            class="app-nav-drawer__action"
            @click="goPage('register')"
          >
            {{ t('nav.register') }}
          </el-button>
        </template>
      </div>
    </el-drawer>
  </div>
</template>
