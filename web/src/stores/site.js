import { defineStore } from 'pinia'

import { api } from '@/api/client'

const VIDEO_EXTS = ['mp4', 'webm', 'mov', 'm4v', 'avi']

const DEFAULT_EXTS = [
  'jpg',
  'jpeg',
  'png',
  'gif',
  'webp',
  'bmp',
  'ico',
  'svg',
  'heic',
  'heif',
  'avif',
  ...VIDEO_EXTS,
]

//: 已知后缀 → MIME。accept 用 MIME 而不是 `.jpg` 这类扩展名列表，手机点上传框才会进
//: 系统相册；只给扩展名时 Android 常把它当成「文件」选择器，只能从文件管理里翻。
const MIME_BY_EXT = {
  avif: 'image/avif',
  bmp: 'image/bmp',
  gif: 'image/gif',
  heic: 'image/heic',
  heif: 'image/heif',
  ico: 'image/x-icon',
  jpeg: 'image/jpeg',
  jpg: 'image/jpeg',
  png: 'image/png',
  svg: 'image/svg+xml',
  tiff: 'image/tiff',
  webp: 'image/webp',
  avi: 'video/x-msvideo',
  m4v: 'video/x-m4v',
  mkv: 'video/x-matroska',
  mov: 'video/quicktime',
  mp4: 'video/mp4',
  webm: 'video/webm',
}

//: 站点允许上传的后缀（不带点、已去重），按视频开关过滤；accept 与前端校验都从这份派生。
function allowedExts(state) {
  const raw = state.uploadAllowedExt ? state.uploadAllowedExt.split(',') : DEFAULT_EXTS
  const exts = raw.map((item) => item.trim().replace(/^\./, '').toLowerCase()).filter(Boolean)
  const unique = [...new Set(exts)]
  return state.allowVideo ? unique : unique.filter((ext) => !VIDEO_EXTS.includes(ext))
}

export const useSiteStore = defineStore('site', {
  state: () => ({
    name: 'sapic',
    keywords: '',
    description: '',
    logo: '',
    background: '',
    backgroundMobile: '',
    backgroundOpacity: 0.6,
    icp: '',
    footer: 'SaintIC. All rights reserved.',
    announcement: '',
    //: 登录页副标题，留空则不显示。
    loginNotice: '登录后可上传与管理图片',
    uploadNotice: '',
    //: 站点是否接受新增上传（只冻结写入，已发布图片照常可访问）。
    uploadEnabled: true,
    //: 单文件上限（MB）按媒体类型分开。
    uploadImageMaxSize: 10,
    uploadVideoMaxSize: 20,
    uploadCountLimit: 10,
    uploadAllowedExt: '',
    allowVideo: true,
    //: 图片有效期（天）：0 表示默认永久 / 不限制上限。
    imageExpireDefaultDays: 0,
    imageExpireMaxDays: 0,
    allowRegister: true,
    passwordLogin: true,
    //: 未配置 SMTP 时验证邮件发不出去，相关入口直接隐藏。
    mailEnabled: false,
    allowAnonymousUpload: false,
    //: 图片访问模式：默认 direct，公开图直接给存储直链。
    linkMode: 'direct',
    //: 与后端默认值一致：个人图床形态下广场是关闭的。
    plazaEnabled: false,
    version: '',
    loaded: false,
  }),

  getters: {
    //: 未配置站点 Logo 时用内置的旧版 logo。
    logoUrl: (state) => state.logo || `${import.meta.env.BASE_URL}logo.png`,

    //: 允许的后缀（不带点），粘贴/拖拽的前端校验按它比对文件名。
    uploadExts: (state) => allowedExts(state),

    //: accept 属性：已知后缀给 MIME（手机才会进相册），未知后缀保留 .ext 兜底。
    uploadAccept: (state) => {
      const rules = allowedExts(state).map((ext) => MIME_BY_EXT[ext] || `.${ext}`)
      return [...new Set(rules)].join(',') || 'image/*'
    },
  },

  actions: {
    async load() {
      try {
        const data = await api.get('/site')
        this.name = data?.name || 'sapic'
        this.keywords = data?.keywords || ''
        this.description = data?.description || ''
        this.logo = data?.logo || ''
        this.background = data?.background || ''
        this.backgroundMobile = data?.background_mobile || ''
        this.backgroundOpacity = Number(data?.background_opacity ?? 0.6)
        this.icp = data?.icp || ''
        this.footer = data?.footer || ''
        this.announcement = data?.announcement || ''
        this.loginNotice = data?.login_notice || ''
        this.uploadNotice = data?.upload_notice || ''
        this.uploadEnabled = data?.upload_enabled !== false
        this.uploadImageMaxSize = Number(data?.upload_image_max_size ?? 10)
        this.uploadVideoMaxSize = Number(data?.upload_video_max_size ?? 20)
        this.uploadCountLimit = Number(data?.upload_count_limit ?? 10)
        this.uploadAllowedExt = data?.upload_allowed_ext || ''
        this.allowVideo = data?.allow_video !== false
        this.imageExpireDefaultDays = Number(data?.image_expire_default_days ?? 0)
        this.imageExpireMaxDays = Number(data?.image_expire_max_days ?? 0)
        this.allowRegister = data?.allow_register !== false
        this.passwordLogin = data?.password_login !== false
        this.mailEnabled = Boolean(data?.mail_enabled)
        this.allowAnonymousUpload = Boolean(data?.allow_anonymous_upload)
        this.linkMode = ['raw-proxy', 'raw-jump', 'direct'].includes(data?.link_mode)
          ? data.link_mode
          : 'direct'
        this.plazaEnabled = data?.plaza_enabled !== false
        this.version = data?.version || ''
      } catch (error) {
        //: 站点信息只影响展示，加载失败时保留默认值。
      } finally {
        this.loaded = true
      }
    },
  },
})
