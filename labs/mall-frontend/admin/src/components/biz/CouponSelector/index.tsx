/**
 * 券选择器（课件：装修页、发券宝、各种营销活动配置都离不开券选择器）
 * 装修场景常用函数式调用，根据 modalType 展示不同选择器。
 */
export interface CouponSelectorProps {
  modalType?: 'single' | 'multi'
  productCode?: string
  onConfirm: (ids: string[]) => void
}

export default function CouponSelector(_props: CouponSelectorProps) {
  // TODO(关4-2) 支持按 productCode 过滤（新增券类型后，装修页也能只挑该类券）
  return <div>coupon selector</div>
}
