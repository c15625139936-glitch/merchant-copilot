/** 购物车：onShow 刷新 + 勾选/加减数量时校验起购、限购、库存、活动库存 */
import { View, Text } from '@tarojs/components'
import { useEffect, useState } from 'react'

interface CartItem { skuId: string; count: number; minBuy: number; maxBuy: number; stock: number; activityStock: number; checked: boolean }

export default function Cart() {
  const [items, setItems] = useState<CartItem[]>([])

  useEffect(() => {
    // 每次 onShow 必须刷新（课件原文）
    refresh()
  }, [])

  function refresh() {
    // TODO(关3-3) 拉购物车接口，展示数据全部来自接口，按结构渲染
  }

  function onCountChange(skuId: string, delta: number) {
    // TODO(关3-3) 校验：count < minBuy（起购）、count > maxBuy（限购）、count > min(stock, activityStock)（库存/活动库存）
    // 不满足时拦截 + 给具体文案（"该商品 2 件起购"/"最多购买 5 件"/"仅剩 3 件"），并打点 cart_count_reject
    throw new Error('TODO(关3-3) onCountChange 未实现')
  }

  return <View className='cart'><Text>共 {items.length} 件</Text></View>
}
