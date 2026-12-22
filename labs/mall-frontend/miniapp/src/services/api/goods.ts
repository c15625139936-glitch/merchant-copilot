/**
 * 商详数据（对应课件 3.2「商详」五条注意）
 * sku 数据由 useGoodsDetail / usePointGoodsDetail 管理
 */
import { useEffect, useState } from 'react'
import { request } from './request'
import { getCachedStore } from '../../common/storeManager'

export interface Sku { sku_id: string; spec: string; price: number; stock_total: number }

export function useGoodsDetail(spuId: string, pageParams: { whId?: string; goodsDeliveryType?: string }) {
  const [data, setData] = useState<any>(null)
  const [error, setError] = useState<{ code: string; msg: string } | null>(null)

  useEffect(() => {
    // TODO(关3-2) 1) whId / goodsDeliveryType 与当前定店仓库及业态比对，冲突则置空取接口值
    // TODO(关3-2) 2) 接口报错（sku 删除 / 库存不足 / 超配送）→ setError，由页面展示兜底页
    // TODO(关3-2) 3) 加购/立即购买分别走 useAddToCart / useBuyNow，规格选择走 useSkuSpec
    request({ url: '/api/goods/detail', data: { spuId, ...pageParams } })
      .then(setData)
      .catch((e) => setError({ code: e.code || 'UNKNOWN', msg: e.message }))
  }, [spuId])

  return { data, error }
}

export function useSkuSpec(spuId: string) {
  // TODO(关3-2) 规格管理器由 Taro.$openSkuSelector 调起；本 hook 负责回填选中 SKU 并触发加购/购买
  return { open: () => { throw new Error('TODO(关3-2) useSkuSpec 未实现') } }
}
