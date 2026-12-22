/**
 * 发券宝（关 4.2 第二件事）
 * 课件原文：发券宝不同发券方式共用同一配置页面，通过 type 区分；新增发券方式时，维护 type 即可。
 */
export default function Fabao() {
  const TYPES = [
    { value: 'MANUAL', label: '手动发放' },
    { value: 'IMPORT', label: '名单导入' },
    { value: 'TAG', label: '按人群标签' },
    // TODO(关4-2) 新增 ORDER_CARE（订单关怀触发：首单有礼 / 单次消费有礼）
  ]
  return <div>{/* TODO(关4-2) 按 type 渲染表单 */}</div>
}
