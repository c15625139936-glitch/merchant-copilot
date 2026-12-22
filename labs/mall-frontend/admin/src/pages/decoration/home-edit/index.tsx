/**
 * 首页装修编辑页（关 4.1 主战场）
 * 需求：给「页面顶部导航」增加「背景色 (backgroundColor)」可配置。
 * 必须走完课件六步 + 一个 extrenJson 约束。
 */
import { Card, Form, Input } from '@tencent/tea-component'
import { useConfigEdit } from './useConfigEdit'

const COMPONENT_ID = 'c_nav_1'

export default function HomeEdit() {
  const { onConfigChange, updateData, savePageContent } = useConfigEdit(COMPONENT_ID)

  return (
    <Card>
      <Form>
        {/* 第 2 步：参考已有表单项，新增一个 backgroundImg，再新增 backgroundColor */}
        <Form.Item label='导航标题' name='title'><Input /></Form.Item>
        {/* TODO(关4-1) 新增：背景色选择器（预置 6 色 + 自定义），onChange 走 react-final-form-hooks */}
        {/* TODO(关4-1) onChange 后调 onConfigChange({ backgroundColor }) */}
        {/* TODO(关4-1) 保存前调 updateData()，保存调 savePageContent() */}
      </Form>
    </Card>
  )
}
