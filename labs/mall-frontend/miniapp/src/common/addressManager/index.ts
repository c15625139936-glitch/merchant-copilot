/** 地址管理（对应课件「地址初始化」） */
import Taro from '@tarojs/taro'

const ADDR_KEY = 'YQ_SELECTED_ADDR'

export interface Address {
  id: string; name: string; phone: string; detail: string; lat: number; lng: number; isDefault?: boolean
}

export function getUserSelectedAddress(): Address | null {
  return (Taro.getStorageSync(ADDR_KEY) as Address) || null
}

export function setUserSelectedAddress(addr: Address) {
  Taro.setStorageSync(ADDR_KEY, addr)
}

/** 选址变更后要重新定店（首页/购物车左上角切换地址触发） */
export async function onAddressChanged(_addr: Address) {
  // TODO(关3-1) 地址变更 → 重新执行 processEnterStore() → 通知购物车/商详刷新
  throw new Error('TODO(关3-1) onAddressChanged 未实现')
}
