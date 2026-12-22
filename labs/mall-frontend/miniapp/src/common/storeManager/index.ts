/**
 * 定店管理（对应课件 3.2「地址和定店」）
 * 目标：把 processEnterStore 的四种分支补齐，并做结果缓存。
 */
import Taro from '@tarojs/taro'

export interface Store {
  store_id: string; name: string; lat: number; lng: number
  delivery_radius_km: number; status: string; support_pickup: boolean
}

const CACHE_KEY = 'YQ_ENTER_STORE'

export async function processEnterStore(): Promise<Store> {
  // TODO(关3-1) 按课件四分支实现：
  // 1) 未登录 + 拒绝定位 → 运营端配置的兜底地址定店
  // 2) 未登录 + 允许定位 → 授权定位定店
  // 3) 已登录 + 有收货地址 → 默认收货地址定店
  // 4) 已登录 + 无地址 + 有授权 → 定位定店；无授权 → 兜底地址定店
  // 注意：status=装修中 的门店不可被选中；结果写缓存，下次优先读缓存。
  throw new Error('TODO(关3-1) processEnterStore 未实现')
}

export function getCachedStore(): Store | null {
  const raw = Taro.getStorageSync(CACHE_KEY)
  return raw ? (raw as Store) : null
}

export function cacheStore(store: Store) {
  Taro.setStorageSync(CACHE_KEY, store)
}
