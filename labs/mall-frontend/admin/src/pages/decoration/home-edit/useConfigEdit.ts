/**
 * 装修配置编辑 hook（课件「开发页面和组件 case」第 3/4/5 步）
 * 关键链路：表单 onChange → redux（useSelector + pageChangeHandle）→ updateData(ActionType.updatePageConfig) → savePageContent
 */
import { useSelector, useDispatch } from 'react-redux'

export function useConfigEdit(componentId: string) {
  const dispatch = useDispatch()
  const pageContent = useSelector((s: any) => s.design.pageContentVO)

  /** 第 4 步：把表单项变化写回 redux */
  function onConfigChange(patch: Record<string, unknown>) {
    // TODO(关4-1) dispatch({ type: 'design/updatePageConfig', payload: { componentId, patch } })
  }

  /** 第 5 步：提交到 store（ActionType.updatePageConfig） */
  function updateData() {
    // TODO(关4-1) 走 ActionType.updatePageConfig，不要直接改 pageContentVO 引用
  }

  /** 第 6 步：保存（savePageContent）—— 新配置写进 extrenJson，不新增 VO 字段 */
  function savePageContent() {
    // TODO(关4-1) 组装 { pageId, pageContentVO } 提交；extrenJson 里存 { [componentId]: patch }
  }

  /** 第 7 步：C 端实时预览联动 —— 找到预览组件读的是哪个 prop，同步过去 */
  function syncPreview() {
    // TODO(关4-1)
  }

  return { pageContent, onConfigChange, updateData, savePageContent, syncPreview }
}
