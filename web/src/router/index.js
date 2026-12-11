import { createRouter, createWebHistory } from 'vue-router'

import { t } from '@/i18n'
import { useSessionStore } from '@/stores/session'
import { useSiteStore } from '@/stores/site'

//: ``meta.title`` 存词表键名而不是中文，切换语言时标题也跟着变。
const routes = [
  {
    path: '/',
    name: 'upload',
    component: () => import('@/views/UploadView.vue'),
    meta: { title: 'nav.home' },
  },
  { path: '/upload', redirect: { name: 'upload' } },
  {
    path: '/plaza',
    name: 'plaza',
    component: () => import('@/views/PlazaView.vue'),
    meta: { title: 'nav.plaza' },
  },
  {
    path: '/images',
    name: 'images',
    component: () => import('@/views/ImagesView.vue'),
    //: 图片列表是个人图库，未登录没有内容可看。
    meta: { requiresAuth: true, title: 'nav.images' },
  },
  {
    path: '/images/:sha',
    name: 'image-detail',
    component: () => import('@/views/ImageDetailView.vue'),
    meta: { title: 'detail.title' },
  },
  {
    path: '/albums',
    name: 'albums',
    component: () => import('@/views/AlbumsView.vue'),
    meta: { requiresAuth: true, title: 'nav.albums' },
  },
  {
    path: '/settings',
    name: 'settings',
    component: () => import('@/views/SettingsView.vue'),
    meta: { requiresAuth: true, title: 'settings.title' },
  },
  {
    //: 后台是一个壳：侧栏在页面间切换，URL 各自独立。
    //: ``/admin`` 默认进入概览页（不做重定向），未授权访问由守卫改写成 404，
    //: 这样地址栏不会有任何跳转痕迹；``/admin/setting`` 保留为规范地址。
    path: '/admin',
    component: () => import('@/layout/AdminLayout.vue'),
    meta: { requiresAdmin: true },
    children: [
      {
        path: '',
        component: () => import('@/views/AdminOverviewView.vue'),
        meta: { title: 'adminOverview.title' },
      },
      {
        path: 'overview',
        name: 'admin-overview',
        component: () => import('@/views/AdminOverviewView.vue'),
        meta: { title: 'adminOverview.title' },
      },
      {
        path: 'setting',
        name: 'admin',
        component: () => import('@/views/AdminView.vue'),
        meta: { title: 'admin.site' },
      },
      {
        path: 'hooks',
        name: 'admin-hooks',
        component: () => import('@/views/HooksView.vue'),
        meta: { title: 'admin.hooks' },
      },
      {
        path: 'backends',
        name: 'admin-backends',
        component: () => import('@/views/BackendsView.vue'),
        meta: { title: 'admin.backends' },
      },
      {
        path: 'users',
        name: 'admin-users',
        component: () => import('@/views/UsersView.vue'),
        meta: { title: 'admin.users' },
      },
      {
        path: 'scheduler',
        name: 'admin-scheduler',
        component: () => import('@/views/AdminSchedulerView.vue'),
        meta: { title: 'admin.scheduler' },
      },
      {
        path: 'review',
        name: 'admin-review',
        component: () => import('@/views/ReviewView.vue'),
        meta: { title: 'admin.review' },
      },
    ],
  },
  {
    path: '/login',
    name: 'login',
    component: () => import('@/views/LoginView.vue'),
    meta: { guestOnly: true, title: 'auth.signIn' },
  },
  {
    path: '/register',
    name: 'register',
    component: () => import('@/views/RegisterView.vue'),
    //: 后台关掉注册（或密码登录）后，直接输入地址也不该进得来。
    meta: { guestOnly: true, requiresRegister: true, title: 'auth.signUp' },
  },
  {
    path: '/:pathMatch(.*)*',
    name: 'not-found',
    component: () => import('@/views/NotFoundView.vue'),
    meta: { title: 'notFound.title' },
  },
]

const router = createRouter({
  history: createWebHistory(),
  routes,
})

router.beforeEach(async (to) => {
  const session = useSessionStore()
  const site = useSiteStore()
  if (!site.loaded) {
    await site.load()
  }
  if (!session.loaded) {
    await session.load()
  }
  //: 广场被后台关掉后，直接访问 /plaza 也退回首页。
  if (to.name === 'plaza' && !site.plazaEnabled) {
    return { name: 'upload' }
  }
  //: 注册入口同理：站点关闭注册或密码登录后，/register 退回登录页，
  //: 后端的 allow_register 校验只是第二道防线。
  if (to.meta.requiresRegister && (!site.allowRegister || !site.passwordLogin)) {
    return { name: 'login' }
  }
  //: 后台对「未登录」与「非管理员」一律当作不存在：不跳登录页、也不提示无权限，
  //: 保持 URL 不变直接把内容渲染成 404，避免向未授权访问者暴露后台入口。
  //: 真正的权限由后端 admin_required 把关，这里只是不给出入口与提示。
  if (to.meta.requiresAdmin && !(session.authenticated && session.isAdmin)) {
    return {
      name: 'not-found',
      params: { pathMatch: to.path.split('/').filter(Boolean) },
      query: to.query,
      hash: to.hash,
      replace: true,
    }
  }
  if (to.meta.requiresAuth && !session.authenticated) {
    return { name: 'login', query: { redirect: to.fullPath } }
  }
  if (to.meta.guestOnly && session.authenticated) {
    return { name: 'upload' }
  }
  return true
})

router.afterEach((to) => {
  const site = useSiteStore()
  const title = to.meta.title ? t(to.meta.title) : ''
  document.title = title ? `${title} · ${site.name}` : site.name
})

export default router
