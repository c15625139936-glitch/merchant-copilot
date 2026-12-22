/** 商详：sku 删除/库存不足/超配送 → 兜底页（课件 3.2 商详注意 2） */
import { View, Text, Button } from '@tarojs/components'
import { useGoodsDetail, useSkuSpec } from '../../services/api/goods'
import { track } from '../../utils/track'

export default function Detail({ spuId, whId, goodsDeliveryType }: { spuId: string; whId?: string; goodsDeliveryType?: string }) {
  const { data, error } = useGoodsDetail(spuId, { whId, goodsDeliveryType })
  const { open } = useSkuSpec(spuId)

  if (error) {
    // TODO(关3-2) 按 error.code 分流：SKU_DELETED / OUT_OF_STOCK / OUT_OF_RANGE 三种文案 + 引导动作
    return <View className='fallback'><Text>商品暂不可售</Text><Button>去逛逛</Button></View>
  }

  return (
    <View className='detail'>
      <Text>{data?.name}</Text>
      <Button onClick={() => { track('sku_selector_open', { spuId }); open() }}>选择规格</Button>
    </View>
  )
}
