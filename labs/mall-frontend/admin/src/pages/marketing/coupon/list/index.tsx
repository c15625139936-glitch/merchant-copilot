/**
 * 优惠券配置页（关 4.2）
 * 课件原文：所有类型的优惠券共用同一个配置页面，通过 productCode 区分券类型。
 * 需求：新增「第 N 件半价」券 → productCode = NTH_HALF
 */
import { Card, Form, Input, Select } from '@tencent/tea-component'

const PRODUCT_CODES = [
  { value: 'FULL_CUT', label: '满减券' },
  { value: 'DISCOUNT', label: '折扣券' },
  { value: 'FREIGHT', label: '运费券' },
  { value: 'GIFT', label: '赠品券' },
  // TODO(关4-2) 新增 NTH_HALF（第 N 件半价）
]

export default function CouponList() {
  return (
    <Card title='新建优惠券'>
      <Form>
        <Form.Item label='券类型'><Select options={PRODUCT_CODES} /></Form.Item>
        {/* TODO(关4-2) 按 productCode 渲染差异化表单：
            FULL_CUT → 门槛金额 + 减免金额
            DISCOUNT → 折扣率 + 最高优惠
            FREIGHT  → 免邮区域
            GIFT     → 赠品 SKU
            NTH_HALF → 触发件数 N + 半价件数（如"第 2 件半价"）
        */}
      </Form>
    </Card>
  )
}
