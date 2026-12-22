import Taro from '@tarojs/taro'
/** 统一请求封装：打点 + 异常上报 + 幂等键 */
export function request<T = any>(opts: { url: string; data?: any; method?: 'GET' | 'POST'; idempotentKey?: string }): Promise<T> {
  return new Promise((resolve, reject) => {
    Taro.request({
      url: opts.url,
      data: opts.data,
      method: opts.method || 'GET',
      header: opts.idempotentKey ? { 'X-Idem-Key': opts.idempotentKey } : {},
      success: (res) => (res.statusCode === 200 ? resolve(res.data as T) : reject(res.data)),
      fail: (err) => reject({ code: 'NETWORK', message: err.errMsg }),
    })
  })
}
