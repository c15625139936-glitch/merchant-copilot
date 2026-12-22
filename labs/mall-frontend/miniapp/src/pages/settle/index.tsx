/**
 * 结算页（课件 3.2「结算」）
 * 结构：apis / hooks / components / handleSettleError / handleCreateOrderError / utils
 * 逻辑：postData 变化 → 调结算接口 → parseSettleData 格式化 → 渲染；下单成功后拉起收银台
 */
import { View, Text } from '@tarojs/components'
import { useEffect, useState } from 'react'

export default function Settle() {
  const [postData, setPostData] = useState<any>({})

  useEffect(() => {
    // postData 更新即请求结算接口（选券、切换业态、切换地址都会触发）
  }, [postData])

  function parseSettleData(raw: any) {
    // TODO(关3-4) 格式化：地址、商品、券可用列表、运费、应付金额
    return raw
  }

  function handleSettleError(err: { code: string; message?: string }) {
    // TODO(关3-4) 分类：GOODS_INVALID→商品异常弹窗；ADDRESS_UNSUPPORTED→重选地址弹窗；COUPON_INVALID→取消勾选+toast；其余→兜底 toast
    throw new Error('TODO(关3-4) handleSettleError 未实现')
  }

  function handleCreateOrderError(err: { code: string; message?: string }) {
    // TODO(关3-4) 下单失败：库存不足/超过限购/优惠变化，分别给弹窗或 toast；重复提交走幂等键
    throw new Error('TODO(关3-4) handleCreateOrderError 未实现')
  }

  return <View className='settle'><Text>应付 ¥0.00</Text></View>
}
