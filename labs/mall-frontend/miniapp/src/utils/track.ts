/**
 * 埋点统一封装（课件 4 通用基础）
 * 铁律：广告位/业务代码一律调 track()，禁止直连 SDK；禁止私自定上报方案，需拉技术成员评审。
 */
type Params = Record<string, string | number | boolean>

// 基座已注入 srInstance（有数 SDK），此处只做类型包装
declare const srInstance: { track: (event: string, params?: Params) => void }

export function track(event: string, params: Params = {}) {
  try {
    srInstance.track(event, { ...params, _t: Date.now() })
  } catch (e) {
    console.error('[track] fail', event, e)   // catch 里必须 console.error（底层会转 aegis）
  }
}

/** 页面曝光：自动埋点兜底，手动补业务参数 */
export function trackPageView(page: string, params: Params = {}) {
  track('page_view', { page, ...params })
}
