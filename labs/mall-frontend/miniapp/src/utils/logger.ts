/**
 * 异常上报（课件 4 通用基础「小程序 - 异常排查与上报」）
 * aegis 已由基座集成；KEY 走 .env.*，变量名必须以 TARO_APP_ 开头。
 */
declare const aegis: { report: (e: unknown) => void }

/** 有边界风险的逻辑一律包 tryCatch，catch 必须 console.error */
export async function safeRun<T>(tag: string, fn: () => Promise<T>, fallback: T): Promise<T> {
  try {
    return await fn()
  } catch (e) {
    console.error('[safeRun]', tag, e)
    aegis.report({ tag, error: String(e) })
    return fallback
  }
}

export function reportError(err: { code?: string; message?: string }, extra: Record<string, unknown> = {}) {
  console.error('[biz-error]', err.code, err.message)
  aegis.report({ ...err, ...extra })
}
